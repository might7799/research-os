import asyncio
import hashlib
import hmac
import json
import logging
import os
import sqlite3
from pathlib import Path
from contextlib import nullcontext
from html.parser import HTMLParser
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote, urlparse

import httpx
import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles

from app.attachments import create_attachments_router, ensure_sqlite_attachment_schema
from app.collaboration_room import build_collaboration_room
from app.evidence_reviews import (
    list_authenticated_relevance_reviews,
    record_authenticated_relevance_review,
)
from app.inference_integrity import assess_inference_integrity
from app.agent_reviews import create_review_decision, list_review_runs
from app.agent_platform import (
    AgentTaskError, IdempotencyConflict, cancel_task, create_task, get_task,
    append_collaboration_message, append_external_agent_response, record_collaboration_handoff,
    list_agents, list_task_events, list_tasks, seed_default_agents,
)
from app.auth import generate_api_token, hash_password, verify_password
from app.config import APP_ENV, DATABASE_URL, PRODUCTION_ENVS, PUBLIC_APP_URL
from app.database import (
    DATABASE_ERRORS,
    get_connection,
    init_db,
    insert_and_get_id,
    is_integrity_error,
    verify_database_connection,
)
from app.postgres_migrations import migrate_postgres_schema
from app.evaluation_lab import SCORING_RUBRIC, dataset_fingerprint, load_cases
from app.research_intelligence import (
    add_cumulative_context,
    build_research_system_instruction,
)
from app.request_limits import SensitiveRouteRateLimitMiddleware
from app.security import (
    create_password_reset_token,
    decode_password_reset_token,
    verify_password_reset_fingerprint,
    decode_token,
    decode_token_value,
    decode_access_token,
    password_fingerprint,
    recovery_window_is_active,
)

logger = logging.getLogger(__name__)

app = FastAPI(title="Research OS", version="1.4.1")

# Capacitor origins plus configurable web origins. Native requests may omit Origin.
configured_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
rate_limit_enabled = os.getenv(
    "RESEARCH_OS_RATE_LIMIT_ENABLED",
    "1" if APP_ENV in PRODUCTION_ENVS or DATABASE_URL.startswith("postgresql://") else "0",
).strip().lower() in {"1", "true", "yes"}
if rate_limit_enabled:
    app.add_middleware(SensitiveRouteRateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys([
        "http://localhost",
        "https://localhost",
        "capacitor://localhost",
        "ionic://localhost",
        *configured_origins,
    ])),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-File-Name"],
)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
app.mount(
    "/assets",
    StaticFiles(directory=FRONTEND_DIST / "assets", check_dir=False),
    name="frontend-assets",
)
if APP_ENV in PRODUCTION_ENVS or DATABASE_URL.startswith("postgresql://"):
    if os.getenv("RESEARCH_OS_AUTO_MIGRATE_POSTGRES", "1").strip().lower() in {"1", "true", "yes"}:
        if not DATABASE_URL.startswith("postgresql://"):
            raise RuntimeError("Explicit PostgreSQL migration requires a PostgreSQL DATABASE_URL")
        migration_result = migrate_postgres_schema()
        logger.info(
            "PostgreSQL schema migration checked; created tables: %s",
            migration_result["created_tables"],
        )
    verify_database_connection()
else:
    init_db()
    ensure_sqlite_attachment_schema()

seed_default_agents()


async def database_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Database operation failed", exc_info=(type(exc), exc, exc.__traceback__))
    if isinstance(exc, (sqlite3.OperationalError, psycopg.OperationalError)):
        return JSONResponse(status_code=503, content={"detail": "Database unavailable"})
    return JSONResponse(status_code=500, content={"detail": "Database operation failed"})


for database_error in DATABASE_ERRORS:
    app.add_exception_handler(database_error, database_error_handler)


class SearchResult(BaseModel):
    title: str
    source: str
    year: int | None = None
    url: str | None = None
    authors: List[str] = Field(default_factory=list)
    doi: str | None = None
    abstract: str | None = None
    citation_count: int | None = None
    source_id: str | None = None


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=40)
    email: str
    password: str = Field(..., min_length=8)


class LoginRequest(BaseModel):
    username: str
    password: str


class GeminiChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=6000)


class GeminiChatRequest(BaseModel):
    messages: List[GeminiChatMessage] = Field(..., min_length=1, max_length=12)


class AiChatSessionCreate(BaseModel):
    title: str = Field(default="محادثة جديدة", min_length=1, max_length=160)


class AiChatSessionUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    archived: Optional[bool] = None


class AiChatMessageCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=6000)


class AgentTaskCreate(BaseModel):
    agent_id: str = Field(default="research_orchestrator", min_length=1, max_length=80)
    task_type: str = Field(default="general_research", min_length=1, max_length=80)
    objective: str = Field(..., min_length=1, max_length=4000)
    context: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=128)


class AgentReviewDecisionCreate(BaseModel):
    decision: Literal["approve", "reject", "request_revision"]
    rationale: str = Field(..., min_length=20, max_length=4000)


class PasswordResetRequest(BaseModel):
    email: str


class PasswordResetConfirm(BaseModel):
    token: str = Field(..., min_length=20)
    password: str = Field(..., min_length=8)


class AccountRecoveryRequest(BaseModel):
    recovery_key: str = Field(..., min_length=32, max_length=256)
    username: str = Field(..., min_length=3, max_length=40)
    new_password: str = Field(..., min_length=8, max_length=256)


class UserProfile(BaseModel):
    id: int
    username: str
    email: str


class SearchHistoryEntry(BaseModel):
    id: int
    query: str
    results: str
    created_at: str


class ClaimCreate(BaseModel):
    claim_text: str = Field(..., min_length=1)
    status: Literal["draft", "active", "resolved", "disputed"] = "draft"
    workspace_id: int | None = None


class EvidenceCreate(BaseModel):
    source_id: str | None = None
    source_title: str = Field(..., min_length=1)
    authors: List[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    url: str | None = None
    excerpt: str | None = None
    source_page_start: int | None = Field(default=None, ge=1)
    source_page_end: int | None = Field(default=None, ge=1)
    source_section: str | None = Field(default=None, max_length=500)
    source_paragraph: int | None = Field(default=None, ge=1)
    source_locator: str | None = Field(default=None, max_length=2000)
    source_location_status: Literal["available", "missing", "not_applicable"] = "missing"
    source_location_method: Literal["manual", "ai"] | None = None
    source_location_recorded_at: str | None = None
    evidence_type: Literal["abstract", "full_text"]
    relation: Literal["supporting", "contradicting", "uncertain"] = "uncertain"
    confidence: float | None = Field(default=None, ge=0, le=1)
    workspace_id: int | None = None


class EvidenceLink(BaseModel):
    evidence_id: int


class EvidenceRelevanceReviewCreate(BaseModel):
    attachment_id: int = Field(..., gt=0)
    relation: Literal["supports", "partially_supports", "contradicts", "neutral", "out_of_scope"]
    rationale: str = Field(..., min_length=20, max_length=4000)


class CollaborationMessageCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=6000)


class CollaborationHandoffCreate(BaseModel):
    objective: str = Field(..., min_length=1, max_length=4000)
    idempotency_key: str = Field(..., min_length=1, max_length=128)


class ExternalAgentResponseCreate(BaseModel):
    provider: str = Field(..., min_length=1, max_length=80)
    agent_name: str = Field(..., min_length=1, max_length=120)
    model: Optional[str] = Field(default=None, max_length=120)
    role: Literal[
        "research", "methodological_review", "adversarial_review",
        "literature_search", "other",
    ] = "research"
    content: str = Field(..., min_length=1, max_length=12000)
    sources: List[str] = Field(default_factory=list, max_length=20)


class ClaimRelationCreate(BaseModel):
    target_claim_id: int
    relation: Literal["supports", "contradicts", "qualifies", "depends_on"]
    workspace_id: int | None = None


class WorkspaceCreate(BaseModel):
    title: str = Field(..., min_length=1)
    research_question: str = Field(..., min_length=1)
    notes: str | None = None


class WorkspaceUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1)
    research_question: str | None = Field(default=None, min_length=1)
    notes: str | None = None


class CouncilInputContract(BaseModel):
    workspace: Dict[str, Any]
    search_history: Dict[str, Any]
    claims: List[Dict[str, Any]]
    evidence: List[Dict[str, Any]]
    claim_relations: List[Dict[str, Any]]
    critic: List[Dict[str, Any]]
    summary: Dict[str, int]


class ConflictAnalysis(BaseModel):
    conflict_id: str
    conflict_type: Literal[
        "evidence_conflict",
        "claim_relation_conflict",
        "mixed_conflict",
    ]
    workspace_id: int
    claim_ids: List[int] = Field(default_factory=list)
    evidence_ids: List[int] = Field(default_factory=list)
    relation_ids: List[int] = Field(default_factory=list)
    supporting_evidence_ids: List[int] = Field(default_factory=list)
    contradicting_evidence_ids: List[int] = Field(default_factory=list)
    source_ids: List[str] = Field(default_factory=list)
    description_structural: str
    traceability: Dict[str, Any]


class ConflictAnalysisResponse(BaseModel):
    workspace_id: int
    conflicts: List[ConflictAnalysis] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)


class DecisionAnalysis(BaseModel):
    decision_id: str
    workspace_id: int
    claim_id: int
    claim_text: str
    decision_status: Literal[
        "insufficient_evidence",
        "unsupported",
        "conflicting",
        "supporting_relation_recorded",
    ]
    reason_code: Literal[
        "no_linked_evidence",
        "no_supporting_evidence",
        "conflict_detected",
        "supporting_relation_without_conflict",
    ]
    critic_status: str | None = None
    evidence_ids: List[int] = Field(default_factory=list)
    supporting_evidence_ids: List[int] = Field(default_factory=list)
    contradicting_evidence_ids: List[int] = Field(default_factory=list)
    uncertain_evidence_ids: List[int] = Field(default_factory=list)
    conflict_ids: List[str] = Field(default_factory=list)
    relation_ids: List[int] = Field(default_factory=list)
    source_ids: List[str] = Field(default_factory=list)
    missing_source_evidence_ids: List[int] = Field(default_factory=list)
    traceability: Dict[str, Any]


class DecisionAnalysisResponse(BaseModel):
    workspace_id: int
    decisions: List[DecisionAnalysis] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)


class SynthesisTraceability(BaseModel):
    claim_ids: List[int] = Field(default_factory=list)
    decision_ids: List[str] = Field(default_factory=list)
    evidence_ids: List[int] = Field(default_factory=list)
    evidence_locations: List[Dict[str, Any]] = Field(default_factory=list)
    conflict_ids: List[str] = Field(default_factory=list)
    relation_ids: List[int] = Field(default_factory=list)
    source_ids: List[str] = Field(default_factory=list)


class InferenceIntegrityAssessment(BaseModel):
    integrity_status: Literal[
        "blocked",
        "traceability_incomplete",
        "quotation_unverified",
        "human_review_pending",
        "reviewed_scientific_assessment_still_required",
    ]
    decision_scope: Literal["recorded_relations_and_traceability_only"]
    scientific_conclusion_permitted: bool
    claim_support_established: bool
    blockers: List[str] = Field(default_factory=list)
    evidence_checks: List[Dict[str, Any]] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)


class ClaimSynthesis(BaseModel):
    claim_id: int
    claim_text: str
    decision_id: str
    decision_status: Literal[
        "insufficient_evidence",
        "unsupported",
        "conflicting",
        "supporting_relation_recorded",
    ]
    critic_status: str | None = None
    supporting_evidence_ids: List[int] = Field(default_factory=list)
    contradicting_evidence_ids: List[int] = Field(default_factory=list)
    uncertain_evidence_ids: List[int] = Field(default_factory=list)
    conflict_ids: List[str] = Field(default_factory=list)
    relation_ids: List[int] = Field(default_factory=list)
    source_ids: List[str] = Field(default_factory=list)
    synthesis_status: Literal[
        "insufficient_evidence",
        "unsupported",
        "supported_with_conflict",
        "supporting_relation_recorded",
        "unresolved",
    ]
    synthesis_statement: str
    limitations: List[str] = Field(default_factory=list)
    inference_integrity: InferenceIntegrityAssessment
    traceability: SynthesisTraceability


class SynthesisSummary(BaseModel):
    claim_count: int
    evidence_count: int
    conflict_count: int
    decision_counts: Dict[str, int]
    unlinked_evidence_ids: List[int] = Field(default_factory=list)


class SynthesisAnalysis(BaseModel):
    synthesis_id: str
    workspace_id: int
    research_question: str
    claim_syntheses: List[ClaimSynthesis] = Field(default_factory=list)
    overall_status: Literal[
        "insufficient_evidence",
        "unsupported",
        "supported_with_conflict",
        "supporting_relation_recorded",
        "unresolved",
    ]
    summary: SynthesisSummary
    traceability: SynthesisTraceability


class VerificationCheck(BaseModel):
    name: str
    status: Literal["passed", "failed", "not_checked", "not_available"]
    evidence: str
    provenance: List[str] = Field(default_factory=list)
    reference: Dict[str, Any] = Field(default_factory=dict)


class ExternalProvenance(BaseModel):
    provider: str
    provider_record: str
    checked_at: str | None = None
    request_target: str | None = None
    verification_type: str
    status: str
    error: str | None = None


class VerificationFinding(BaseModel):
    finding_type: str
    status: Literal[
        "passed",
        "failed",
        "detected",
        "not_checked",
        "not_available",
    ]
    provider: str
    message: str
    evidence: Dict[str, Any] = Field(default_factory=dict)
    provenance: ExternalProvenance


class SourceVerification(BaseModel):
    source_key: str
    source_id: str | None = None
    title: str
    authors: List[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    url: str | None = None
    evidence_ids: List[int] = Field(default_factory=list)
    claim_ids: List[int] = Field(default_factory=list)
    verification_status: Literal[
        "verified",
        "partially_verified",
        "insufficiently_verified",
        "unverified",
    ]
    verification_checks: List[VerificationCheck] = Field(default_factory=list)
    verification_findings: List[VerificationFinding] = Field(default_factory=list)
    external_provenance: List[ExternalProvenance] = Field(default_factory=list)
    verification_flags: List[str] = Field(default_factory=list)
    traceability: Dict[str, Any]


class SourceVerificationResponse(BaseModel):
    workspace_id: int
    sources: List[SourceVerification] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)


class EvidenceQualityFinding(BaseModel):
    dimension: str
    status: Literal["passed", "failed", "not_available", "not_assessed"]
    value: Any = None
    message: str
    provenance: List[str] = Field(default_factory=list)


class EvidenceQualityAssessment(BaseModel):
    evidence_id: int
    claim_ids: List[int] = Field(default_factory=list)
    source_key: str | None = None
    source_verification_status: str | None = None
    source_verification_findings: List[VerificationFinding] = Field(default_factory=list)
    quality_assessment_status: Literal[
        "assessable",
        "partially_assessable",
        "insufficient_information",
        "not_assessed",
    ]
    traceability_status: Literal["strong", "partial", "insufficient"]
    linkage_status: Literal["linked_to_claim", "linked_to_multiple_claims", "unlinked"]
    relation: Literal["supporting", "contradicting", "uncertain"]
    evidence_type: Literal["abstract", "full_text"]
    confidence: float | None = None
    confidence_status: Literal["recorded", "not_provided"]
    findings: List[EvidenceQualityFinding] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    traceability: Dict[str, Any]


class EvidenceQualityResponse(BaseModel):
    workspace_id: int
    assessments: List[EvidenceQualityAssessment] = Field(default_factory=list)
    unlinked_evidence: List[EvidenceQualityAssessment] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)


class ExtractionSourceLocation(BaseModel):
    page: int | None = Field(default=None, ge=1)
    section: str | None = None
    paragraph: int | None = Field(default=None, ge=1)
    offset: str | None = None
    locator: str | None = None
    status: Literal["available", "not_available"] = "not_available"


class ExtractionRawInputReference(BaseModel):
    reference_type: Literal["evidence_excerpt", "source_location", "not_available"]
    reference: str | None = None
    status: Literal["available", "not_available"]


class ExtractionProvenance(BaseModel):
    source_type: Literal["evidence", "source_verification", "manual_record"]
    source_id: str | None = None
    evidence_id: int
    source_location: ExtractionSourceLocation
    extraction_method: Literal["manual", "ai"]
    created_at: str


class EvidenceExtraction(BaseModel):
    extraction_id: str
    evidence_id: int
    claim_ids: List[int] = Field(default_factory=list)
    dimension: Literal[
        "study_design",
        "sample_size",
        "population",
        "context",
        "effect_size",
        "limitations",
        "risk_of_bias_information",
    ]
    extracted_value: Any = None
    extraction_method: Literal["manual", "ai"]
    extraction_confidence: float | None = Field(default=None, ge=0, le=1)
    extraction_confidence_status: Literal["recorded", "not_provided"]
    source_location: ExtractionSourceLocation
    raw_input_reference: ExtractionRawInputReference
    verification_state: Literal["not_verified", "verified", "rejected", "needs_review"]
    human_review_state: Literal["not_reviewed", "approved", "rejected", "needs_review"]
    provenance: ExtractionProvenance


class ClaimAnalysis(BaseModel):
    claim_id: int
    claim_text: str
    critic_status: Literal[
        "unsupported",
        "uncertain",
        "abstract_only",
        "supporting_evidence_present",
        "conflicting",
    ]
    supporting_evidence_ids: List[int] = Field(default_factory=list)
    contradicting_evidence_ids: List[int] = Field(default_factory=list)
    uncertain_evidence_ids: List[int] = Field(default_factory=list)
    related_claim_ids: List[int] = Field(default_factory=list)
    evidence_count: int = 0
    supporting_count: int = 0
    contradicting_count: int = 0
    uncertain_count: int = 0
    evidence_assessments: List["EvidenceAssessment"] = Field(default_factory=list)
    evidence_completeness_summary: Dict[str, int] = Field(default_factory=dict)
    conflict_count: int = 0
    conflicts: List[ConflictAnalysis] = Field(default_factory=list)
    conflict_types: List[str] = Field(default_factory=list)
    analysis_flags: List[str] = Field(default_factory=list)


class EvidenceAssessment(BaseModel):
    evidence_id: int
    claim_ids: List[int] = Field(default_factory=list)
    source_id: str | None = None
    source_title: str
    evidence_type: Literal["abstract", "full_text"]
    relation: Literal["supporting", "contradicting", "uncertain"]
    confidence: float | None = None
    source_reference: Dict[str, Any]
    excerpt_present: bool
    traceability: Dict[str, Any]
    assessment_flags: List[str] = Field(default_factory=list)
    completeness: Literal["complete", "partial", "insufficient_metadata"]


class EvidenceAssessmentResponse(BaseModel):
    workspace_id: int
    assessments: List[EvidenceAssessment] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)


class CouncilAnalysis(BaseModel):
    claims: List[ClaimAnalysis] = Field(default_factory=list)
    evidence: List[EvidenceAssessment] = Field(default_factory=list)
    conflicts: List[ConflictAnalysis] = Field(default_factory=list)


class CouncilFoundationResponse(BaseModel):
    input: CouncilInputContract
    analysis: CouncilAnalysis


EVIDENCE_CONFIDENCE_HIGH_THRESHOLD = 0.8
EVIDENCE_CONFIDENCE_MEDIUM_THRESHOLD = 0.4
DOI_PATTERN = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
DEFAULT_CROSSREF_TIMEOUT = 5.0


@dataclass
class ExternalProviderResult:
    status: str
    provider: str
    provider_record: str
    request_target: str | None
    checked_at: str | None
    metadata: Dict[str, Any]
    error: str | None = None


class CrossrefClient:
    provider = "Crossref"
    base_url = "https://api.crossref.org/works/"

    def __init__(self, timeout: float = DEFAULT_CROSSREF_TIMEOUT):
        self.timeout = timeout

    def fetch(self, doi: str) -> ExternalProviderResult:
        canonical_doi = normalize_doi(doi)
        checked_at = datetime.now(timezone.utc).isoformat()
        if not canonical_doi or not DOI_PATTERN.fullmatch(canonical_doi):
            return ExternalProviderResult(
                status="not_checked", provider=self.provider,
                provider_record="DOI metadata record", request_target=None,
                checked_at=checked_at, metadata={},
                error="A valid DOI is required for Crossref lookup.",
            )
        request_target = f"{self.base_url}{quote(canonical_doi, safe='')}"
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
                response = client.get(
                    request_target,
                    headers={"Accept": "application/json", "User-Agent": "Research-OS/0.2"},
                )
            if response.status_code == 404:
                return ExternalProviderResult(
                    status="not_found",
                    provider=self.provider,
                    provider_record="DOI metadata record",
                    request_target=request_target,
                    checked_at=checked_at,
                    metadata={},
                    error="Crossref did not find this DOI.",
                )
            if response.status_code == 429:
                return ExternalProviderResult(
                    status="not_checked",
                    provider=self.provider,
                    provider_record="DOI metadata record",
                    request_target=request_target,
                    checked_at=checked_at,
                    metadata={},
                    error="Crossref rate limit (HTTP 429).",
                )
            if response.status_code >= 500:
                return ExternalProviderResult(
                    status="not_checked",
                    provider=self.provider,
                    provider_record="DOI metadata record",
                    request_target=request_target,
                    checked_at=checked_at,
                    metadata={},
                    error=f"Crossref provider unavailable (HTTP {response.status_code}).",
                )
            response.raise_for_status()
            message = response.json().get("message", {})
            date_parts = (
                message.get("published-print", {}).get("date-parts")
                or message.get("published-online", {}).get("date-parts")
                or message.get("issued", {}).get("date-parts")
                or []
            )
            authors = [
                " ".join(filter(None, [author.get("given"), author.get("family")]))
                for author in message.get("author", [])
            ]
            return ExternalProviderResult(
                status="passed",
                provider=self.provider,
                provider_record="DOI metadata record",
                request_target=request_target,
                checked_at=checked_at,
                metadata={
                    "doi": normalize_doi(message.get("DOI")),
                    "title": (message.get("title") or [None])[0],
                    "authors": [author for author in authors if author],
                    "year": date_parts[0][0] if date_parts and date_parts[0] else None,
                    "container_title": (message.get("container-title") or [None])[0],
                    "publisher": message.get("publisher"),
                    "abstract": clean_jats_abstract(message.get("abstract")),
                },
            )
        except httpx.TimeoutException:
            return ExternalProviderResult(
                status="not_checked", provider=self.provider,
                provider_record="DOI metadata record", request_target=request_target,
                checked_at=checked_at, metadata={}, error="Crossref request timed out.",
            )
        except httpx.HTTPError as error:
            return ExternalProviderResult(
                status="not_checked", provider=self.provider,
                provider_record="DOI metadata record", request_target=request_target,
                checked_at=checked_at, metadata={}, error=f"Crossref request failed: {error}.",
            )
        except (ValueError, KeyError) as error:
            return ExternalProviderResult(
                status="not_checked", provider=self.provider,
                provider_record="DOI metadata record", request_target=request_target,
                checked_at=checked_at, metadata={}, error=f"Crossref response was invalid: {error}.",
            )


class RetractionClient:
    provider = "Retraction registry unavailable"

    def check(self, doi: str) -> ExternalProviderResult:
        return ExternalProviderResult(
            status="not_checked",
            provider=self.provider,
            provider_record="Retraction/correction record",
            request_target=None,
            checked_at=None,
            metadata={},
            error="No reliable retraction or correction provider is configured.",
        )


def normalize_title(value: str | None) -> str:
    if not value:
        return ""
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[^\w\s]", "", value, flags=re.UNICODE)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def normalize_doi(value: str | None) -> str:
    if not value:
        return ""
    normalized = re.sub(
        r"^https?://(dx\.)?doi\.org/",
        "",
        value.strip(),
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"^doi:", "", normalized, flags=re.IGNORECASE)
    return normalized.lower().strip()


class _JATSAbstractParser(HTMLParser):
    _BLOCK_TAGS = {"p", "jats:p", "sec", "jats:sec", "title", "jats:title", "div", "br"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag.lower() in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        self.parts.append(data)


def clean_jats_abstract(value: str | None) -> str | None:
    if not value:
        return None
    parser = _JATSAbstractParser()
    try:
        parser.feed(value)
        parser.close()
        cleaned = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
        return cleaned or None
    except Exception:
        logger.exception("Failed to parse Crossref JATS abstract")
        return re.sub(r"<[^>]*>", " ", value).strip() or None


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def deduplicate_results(results: List[SearchResult]) -> List[SearchResult]:
    unique: Dict[str, SearchResult] = {}
    for item in results:
        key = normalize_doi(item.doi) or item.source_id or normalize_title(item.title)
        if not key:
            continue
        if key not in unique:
            unique[key] = item
    return list(unique.values())


def rank_results(results: List[SearchResult], query: str) -> List[SearchResult]:
    query_terms = set(normalize_title(query).split())
    normalized_query = normalize_title(query)

    def score(item: SearchResult) -> tuple[int, int]:
        normalized_title = normalize_title(item.title)
        title_terms = set(normalized_title.split())
        exact_phrase = int(bool(normalized_query and normalized_query in normalized_title))
        return exact_phrase, len(query_terms & title_terms)

    return [item for _, item in sorted(enumerate(results), key=lambda entry: (score(entry[1]), -entry[0]), reverse=True)]


def openalex_abstract(value: Dict[str, Any] | None) -> str | None:
    if not value:
        return None
    words = [word for position, word in sorted((position, word) for word, positions in value.items() for position in positions)]
    return " ".join(words) if words else None


async def fetch_openalex(query: str) -> List[SearchResult]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(
            "https://api.openalex.org/works",
            params={"search": query, "per_page": 5, "select": "id,title,publication_year,primary_location,authorships,doi,ids,abstract_inverted_index,cited_by_count"},
        )
        response.raise_for_status()
        payload = response.json()

    results: List[SearchResult] = []
    for item in payload.get("results", [])[:5]:
        title = item.get("title") or "Untitled"
        loc = (item.get("primary_location") or {})
        doi = normalize_doi(item.get("doi")) or None
        url = loc.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else item.get("id"))
        year = item.get("publication_year")
        authors = [author.get("author", {}).get("display_name") for author in item.get("authorships", [])]
        results.append(SearchResult(
            title=title,
            source="OpenAlex",
            year=year,
            url=url,
            authors=[author for author in authors if author],
            doi=doi,
            abstract=openalex_abstract(item.get("abstract_inverted_index")),
            citation_count=item.get("cited_by_count"),
            source_id=item.get("id"),
        ))
    return results


async def fetch_semantic_scholar(query: str) -> List[SearchResult]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params={
                "query": query,
                "limit": 5,
                "fields": "title,year,url,externalIds,authors,abstract,citationCount,paperId",
                "sort": "relevance",
            },
        )
        response.raise_for_status()
        payload = response.json()

    results: List[SearchResult] = []
    for item in payload.get("data", [])[:5]:
        title = item.get("title") or "Untitled"
        year = item.get("year")
        external_ids = item.get("externalIds") or {}
        doi = normalize_doi(external_ids.get("DOI")) or None
        url = item.get("url") or (f"https://doi.org/{doi}" if doi else None)
        results.append(SearchResult(
            title=title,
            source="Semantic Scholar",
            year=year,
            url=url,
            authors=[author.get("name") for author in item.get("authors", []) if author.get("name")],
            doi=doi,
            abstract=clean_jats_abstract(item.get("abstract")),
            citation_count=item.get("citationCount"),
            source_id=item.get("paperId"),
        ))
    return results


async def fetch_crossref(query: str) -> List[SearchResult]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(
            "https://api.crossref.org/works",
            params={"query.title": query, "rows": 5, "select": "title,URL,issued,author,DOI,abstract,is-referenced-by-count"},
        )
        response.raise_for_status()
        payload = response.json()

    results: List[SearchResult] = []
    for item in payload.get("message", {}).get("items", [])[:5]:
        titles = item.get("title") or []
        title = (titles[0] if titles and titles[0] else "Untitled")
        doi = normalize_doi(item.get("DOI")) or None
        url = item.get("URL") or (f"https://doi.org/{doi}" if doi else None)
        issued = item.get("issued", {})
        year = None
        if issued and "date-parts" in issued and issued["date-parts"]:
            year = issued["date-parts"][0][0]
        results.append(SearchResult(
            title=title,
            source="Crossref",
            year=year,
            url=url,
            authors=[" ".join(part for part in (author.get("given"), author.get("family")) if part) for author in item.get("author", []) if author.get("given") or author.get("family")],
            doi=doi,
            abstract=item.get("abstract"),
            citation_count=item.get("is-referenced-by-count"),
            source_id=doi,
        ))
    return results


async def fetch_source_safely(source_name: str, fetcher, query: str) -> tuple[str, List[SearchResult], str | None]:
    try:
        return source_name, await fetcher(query), None
    except Exception:
        logger.exception("External research source failed: %s", source_name)
        return source_name, [], "Source unavailable"


def get_user_by_username(username: str) -> Dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> Dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    return dict(row) if row else None


def get_user_by_api_token(token: str) -> Dict[str, Any] | None:
    digest = token_digest(token)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE api_token = ?",
            (digest,),
        ).fetchone()
        if not row:
            # One-time compatibility path: migrate legacy plaintext tokens on use.
            row = conn.execute(
                "SELECT * FROM users WHERE api_token = ?",
                (token,),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE users SET api_token = ? WHERE id = ? AND api_token = ?",
                    (digest, row["id"], token),
                )
    return dict(row) if row else None


def get_user_from_access_token(token: str) -> Dict[str, Any]:
    claims = decode_access_token(token)
    user = get_user_by_username(claims["sub"])
    if not user or not hmac.compare_digest(password_fingerprint(user["password_hash"]), claims["pwd"]):
        raise HTTPException(status_code=401, detail="Invalid token")
    return user


def get_current_user(user_token: str = Depends(decode_token)) -> Dict[str, Any]:
    return get_user_from_access_token(user_token)


app.include_router(create_attachments_router(get_current_user))


def get_owned_workspace(user_id: int, workspace_id: int) -> Dict[str, Any]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM research_workspaces WHERE id = ? AND user_id = ?",
            (workspace_id, user_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Workspace not found or not owned by user")
    return dict(row)


def source_location_trace(evidence: Dict[str, Any]) -> Dict[str, Any]:
    """Return canonical passage-locator metadata without inferring a location."""
    legacy_status = evidence.get("source_location_status") or "missing"
    locator_values = (
        evidence.get("source_page_start"),
        evidence.get("source_page_end"),
        evidence.get("source_section"),
        evidence.get("source_paragraph"),
        evidence.get("source_locator"),
    )
    has_locator = any(
        value is not None and (not isinstance(value, str) or bool(value.strip()))
        for value in locator_values
    )
    if legacy_status == "not_applicable":
        locator_status = "locator_not_applicable"
    elif legacy_status == "available" and has_locator:
        locator_status = "locator_present"
    else:
        locator_status = "locator_missing"
    return {
        "evidence_id": evidence.get("id"),
        "status": locator_status,
        "page_start": evidence.get("source_page_start"),
        "page_end": evidence.get("source_page_end"),
        "section": evidence.get("source_section"),
        "paragraph": evidence.get("source_paragraph"),
        "locator": evidence.get("source_locator"),
        "method": evidence.get("source_location_method"),
        "recorded_at": evidence.get("source_location_recorded_at"),
    }


def quote_verification_trace_by_evidence(
    user_id: int, evidence_ids: List[int],
) -> Dict[int, Dict[str, Any]]:
    """Return the latest owner-scoped quote audit for each evidence record."""
    ids = sorted({int(value) for value in evidence_ids})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT id, evidence_id, attachment_id, source_attachment_sha256, extracted_text_sha256,
                   excerpt_sha256, verification_status, verification_method,
                   occurrence_count, exact_offsets_json, page, source_text_truncated, created_at
            FROM quote_verification_audit
            WHERE user_id = ? AND evidence_id IN ({placeholders})
            ORDER BY id DESC
            """,
            (user_id, *ids),
        ).fetchall()
    latest: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        evidence_id = int(row["evidence_id"])
        if evidence_id in latest:
            continue
        verification_status = row["verification_status"]
        try:
            exact_offsets = json.loads(row["exact_offsets_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            exact_offsets = []
        unique_literal_match = (
            verification_status == "exact_match"
            and row["verification_method"] == "literal_substring"
            and int(row["occurrence_count"] or 0) == 1
            and not bool(row["source_text_truncated"])
            and isinstance(exact_offsets, list)
            and len(exact_offsets) == 1
            and isinstance(exact_offsets[0], int)
            and not isinstance(exact_offsets[0], bool)
            and exact_offsets[0] >= 0
        )
        latest[evidence_id] = {
            "status": "unique_literal_match_recorded" if unique_literal_match else verification_status,
            "verification_id": int(row["id"]),
            "attachment_id": row["attachment_id"],
            "verification_status": verification_status,
            "method": row["verification_method"],
            "occurrence_count": int(row["occurrence_count"] or 0),
            "exact_offsets": exact_offsets,
            "page": row["page"],
            "source_text_truncated": bool(row["source_text_truncated"]),
            "source_attachment_sha256": row["source_attachment_sha256"],
            "extracted_text_sha256": row["extracted_text_sha256"],
            "excerpt_sha256": row["excerpt_sha256"],
            "verified_at": row["created_at"],
            "source_authenticity": "not_assessed",
            "contextual_fidelity": "not_assessed",
            "claim_support": "not_inferred_from_quote_match",
        }
    return latest


def human_relevance_review_trace_by_claim_evidence(
    user_id: int, decisions: List[DecisionAnalysis],
) -> Dict[tuple[int, int], Dict[str, Any]]:
    """Return latest reviews with their current claim, excerpt, attachment and quote snapshot checked."""
    pairs = {
        (int(decision.claim_id), int(evidence_id))
        for decision in decisions
        for evidence_id in decision.evidence_ids
    }
    evidence_ids = sorted({evidence_id for _, evidence_id in pairs})
    if not evidence_ids:
        return {}
    latest_quotes = quote_verification_trace_by_evidence(user_id, evidence_ids)
    placeholders = ",".join("?" for _ in evidence_ids)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT r.id, r.claim_id, r.evidence_id, r.attachment_id, r.quote_verification_id,
                   r.relation, r.reviewer_user_id, r.reviewer_auth_method, r.claim_sha256,
                   r.source_attachment_sha256, r.extracted_text_sha256, r.excerpt_sha256,
                   r.verification_status, r.verification_method, r.occurrence_count,
                   r.exact_offsets_json, r.page, r.source_text_truncated, r.created_at,
                   c.claim_text AS current_claim_text,
                   e.excerpt AS current_excerpt,
                   a.sha256 AS current_attachment_sha256,
                   q.id AS current_verification_id,
                   q.source_attachment_sha256 AS current_verified_attachment_sha256,
                   q.extracted_text_sha256 AS current_extracted_text_sha256,
                   q.excerpt_sha256 AS current_verified_excerpt_sha256,
                   q.verification_status AS current_verification_status,
                   q.verification_method AS current_verification_method,
                   q.occurrence_count AS current_occurrence_count,
                   q.exact_offsets_json AS current_exact_offsets_json,
                   q.page AS current_page,
                   q.source_text_truncated AS current_source_text_truncated
            FROM evidence_relevance_reviews r
            LEFT JOIN claims c ON c.id = r.claim_id AND c.user_id = r.user_id
            LEFT JOIN evidence e ON e.id = r.evidence_id AND e.user_id = r.user_id
            LEFT JOIN attachments a ON a.id = r.attachment_id
                 AND a.user_id = r.user_id
                 AND a.scope_type = 'evidence'
                 AND a.scope_id = r.evidence_id
            LEFT JOIN quote_verification_audit q ON q.id = r.quote_verification_id
                 AND q.user_id = r.user_id
                 AND q.evidence_id = r.evidence_id
                 AND q.attachment_id = r.attachment_id
            WHERE r.user_id = ? AND r.evidence_id IN ({placeholders})
            ORDER BY r.id DESC
            """,
            (user_id, *evidence_ids),
        ).fetchall()
    latest: Dict[tuple[int, int], Dict[str, Any]] = {}
    for row in rows:
        key = (int(row["claim_id"]), int(row["evidence_id"]))
        if key not in pairs or key in latest:
            continue
        stale_reasons = []
        if row["current_claim_text"] is None:
            stale_reasons.append("claim_unavailable")
        elif hashlib.sha256(row["current_claim_text"].encode("utf-8")).hexdigest() != row["claim_sha256"]:
            stale_reasons.append("claim_changed")
        if row["current_excerpt"] is None:
            stale_reasons.append("evidence_excerpt_unavailable")
        elif hashlib.sha256(row["current_excerpt"].encode("utf-8")).hexdigest() != row["excerpt_sha256"]:
            stale_reasons.append("evidence_excerpt_changed")
        if row["current_attachment_sha256"] is None:
            stale_reasons.append("source_attachment_unavailable")
        elif row["current_attachment_sha256"] != row["source_attachment_sha256"]:
            stale_reasons.append("source_attachment_changed")
        if row["current_verification_id"] is None:
            stale_reasons.append("quotation_verification_unavailable")
        else:
            comparisons = (
                (row["current_verified_attachment_sha256"], row["source_attachment_sha256"], "verified_attachment_digest_mismatch"),
                (row["current_extracted_text_sha256"], row["extracted_text_sha256"], "extracted_source_digest_mismatch"),
                (row["current_verified_excerpt_sha256"], row["excerpt_sha256"], "verified_excerpt_digest_mismatch"),
                (row["current_verification_status"], row["verification_status"], "verification_status_changed"),
                (row["current_verification_method"], row["verification_method"], "verification_method_changed"),
                (int(row["current_occurrence_count"] or 0), int(row["occurrence_count"] or 0), "quotation_occurrence_count_changed"),
                (row["current_exact_offsets_json"], row["exact_offsets_json"], "quotation_offsets_changed"),
                (row["current_page"], row["page"], "quotation_page_changed"),
                (bool(row["current_source_text_truncated"]), bool(row["source_text_truncated"]), "source_truncation_status_changed"),
            )
            stale_reasons.extend(reason for current, recorded, reason in comparisons if current != recorded)
        latest_quote = latest_quotes.get(key[1], {})
        quote_matches_latest = (
            latest_quote.get("verification_id") == int(row["quote_verification_id"])
            and latest_quote.get("status") == "unique_literal_match_recorded"
        )
        if not quote_matches_latest:
            stale_reasons.append("review_not_bound_to_latest_quote_verification")
        latest[key] = {
            "status": "stale" if stale_reasons else "human_review_recorded",
            "snapshot_status": "stale" if stale_reasons else "current",
            "snapshot_stale_reasons": stale_reasons,
            "quote_verification_matches_latest": quote_matches_latest,
            "review_id": int(row["id"]),
            "claim_id": key[0],
            "evidence_id": key[1],
            "attachment_id": row["attachment_id"],
            "quote_verification_id": int(row["quote_verification_id"]),
            "relation": row["relation"],
            "reviewer_user_id": int(row["reviewer_user_id"]),
            "reviewer_auth_method": row["reviewer_auth_method"],
            "claim_sha256": row["claim_sha256"],
            "source_attachment_sha256": row["source_attachment_sha256"],
            "extracted_text_sha256": row["extracted_text_sha256"],
            "excerpt_sha256": row["excerpt_sha256"],
            "reviewed_at": row["created_at"],
            "scientific_validity": "not_determined",
            "claim_truth": "not_determined",
            "automatic_relation_inference": False,
        }
    return latest

def evidence_traceability_record(
    evidence: Dict[str, Any],
    quote_verification_by_evidence: Dict[int, Dict[str, Any]] | None = None,
    human_review_by_claim_evidence: Dict[tuple[int, int], Dict[str, Any]] | None = None,
    claim_id: int | None = None,
) -> Dict[str, Any]:
    record = source_location_trace(evidence)
    quote_verification_by_evidence = quote_verification_by_evidence or {}
    evidence_id = evidence.get("id")
    evidence_key = int(evidence_id) if evidence_id is not None else -1
    record["quote_verification"] = quote_verification_by_evidence.get(
        evidence_key,
        {
            "status": "not_checked",
            "verification_id": None,
            "attachment_id": None,
            "verification_status": None,
            "method": None,
            "occurrence_count": 0,
            "page": None,
            "source_text_truncated": None,
            "source_attachment_sha256": None,
            "extracted_text_sha256": None,
            "excerpt_sha256": None,
            "verified_at": None,
            "source_authenticity": "not_assessed",
            "contextual_fidelity": "not_assessed",
            "claim_support": "not_inferred_from_quote_match",
        },
    )
    human_review_by_claim_evidence = human_review_by_claim_evidence or {}
    def align_human_review(review: Dict[str, Any]) -> Dict[str, Any]:
        aligned = dict(review)
        if aligned.get("status") == "human_review_recorded":
            latest_verification_id = record["quote_verification"].get("verification_id")
            matches_latest = (
                latest_verification_id is not None
                and aligned.get("quote_verification_id") == latest_verification_id
            )
            aligned["quote_verification_matches_latest"] = matches_latest
            if not matches_latest:
                aligned["status"] = "human_review_recorded_for_prior_verification"
        else:
            aligned["quote_verification_matches_latest"] = None
        return aligned

    if claim_id is not None:
        record["human_relevance_review"] = align_human_review(
            human_review_by_claim_evidence.get(
                (int(claim_id), evidence_key),
                {"status": "not_reviewed", "review_id": None, "relation": None,
                 "quote_verification_id": None, "reviewed_at": None,
                 "scientific_validity": "not_determined", "claim_truth": "not_determined",
                 "automatic_relation_inference": False},
            )
        )
    else:
        record["human_relevance_reviews"] = [
            align_human_review(review)
            for (review_claim_id, review_evidence_id), review in human_review_by_claim_evidence.items()
            if review_evidence_id == evidence_key
        ]
    return record


def evidence_from_row(row: Any) -> Dict[str, Any]:
    item = dict(row)
    try:
        item["authors"] = json.loads(item["authors"])
    except (TypeError, json.JSONDecodeError):
        item["authors"] = []
    item["locator_status"] = source_location_trace(item)["status"]
    return item


def claim_response(user_id: int, claim_id: int, conn=None) -> Dict[str, Any]:
    connection_context = get_connection() if conn is None else nullcontext(conn)
    with connection_context as conn:
        claim = conn.execute(
            "SELECT id, claim_text, status, workspace_id, created_at FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user_id),
        ).fetchone()
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found")
        evidence_rows = conn.execute(
            """
            SELECT e.* FROM evidence e
            JOIN claim_evidence ce ON ce.evidence_id = e.id
            WHERE ce.claim_id = ? AND e.user_id = ?
            ORDER BY e.id
            """,
            (claim_id, user_id),
        ).fetchall()

    evidence = [evidence_from_row(row) for row in evidence_rows]
    return {
        **dict(claim),
        "evidence_ids": [item["id"] for item in evidence],
        "evidence": evidence,
    }


def claim_relation_response(relation_row: Any) -> Dict[str, Any]:
    row = dict(relation_row)
    return {
        "id": row["id"],
        "source_claim_id": row["source_claim_id"],
        "target_claim_id": row["target_claim_id"],
        "relation": row["relation"],
        "created_at": row["created_at"],
        "workspace_id": row.get("workspace_id"),
    }


def workspace_response(user_id: int, workspace_id: int) -> Dict[str, Any]:
    workspace = get_owned_workspace(user_id, workspace_id)
    with get_connection() as conn:
        search_rows = conn.execute(
            "SELECT id, query, results, created_at, workspace_id FROM searches WHERE id IS NOT NULL AND user_id = ? AND workspace_id = ? ORDER BY created_at DESC",
            (user_id, workspace_id),
        ).fetchall()
        claim_rows = conn.execute(
            "SELECT id FROM claims WHERE user_id = ? AND workspace_id = ? ORDER BY created_at",
            (user_id, workspace_id),
        ).fetchall()
        evidence_rows = conn.execute(
            "SELECT * FROM evidence WHERE user_id = ? AND workspace_id = ? ORDER BY created_at",
            (user_id, workspace_id),
        ).fetchall()
        relation_rows = conn.execute(
            "SELECT * FROM claim_relations WHERE user_id = ? AND workspace_id = ? ORDER BY created_at",
            (user_id, workspace_id),
        ).fetchall()

        claims = []
        for row in claim_rows:
            claim_id = row["id"]
            claim = claim_response(user_id, claim_id, conn=conn)
            claim["relations"] = [
                claim_relation_response(relation)
                for relation in relation_rows
                if relation["source_claim_id"] == claim_id or relation["target_claim_id"] == claim_id
            ]
            claim["critic"] = claim_critic_response(user_id, claim_id, conn=conn)
            claims.append(claim)

    return {
        **workspace,
        "searches": [dict(row) for row in search_rows],
        "claims": claims,
        "evidence": [evidence_from_row(row) for row in evidence_rows],
        "claim_relations": [claim_relation_response(row) for row in relation_rows],
        "summary": {
            "search_count": len(search_rows),
            "claim_count": len(claims),
            "evidence_count": len(evidence_rows),
            "claim_relation_count": len(relation_rows),
        },
    }


def research_memory_response(user_id: int, workspace_id: int) -> Dict[str, Any]:
    workspace_view = workspace_response(user_id, workspace_id)
    claims = workspace_view["claims"]
    return {
        "workspace": {
            "id": workspace_view["id"],
            "title": workspace_view["title"],
            "research_question": workspace_view["research_question"],
            "notes": workspace_view.get("notes"),
            "created_at": workspace_view["created_at"],
            "updated_at": workspace_view["updated_at"],
        },
        "search_history": {
            "count": len(workspace_view["searches"]),
            "items": workspace_view["searches"],
        },
        "claims": claims,
        "evidence": workspace_view["evidence"],
        "claim_relations": workspace_view["claim_relations"],
        "critic": [
            {
                "claim_id": claim["id"],
                "audit_status": claim["critic"]["audit_status"],
                "issues": claim["critic"]["issues"],
            }
            for claim in claims
        ],
        "summary": workspace_view["summary"],
    }


def council_input_from_memory(memory: Dict[str, Any]) -> CouncilInputContract:
    return CouncilInputContract.model_validate(memory)


def evidence_source_reference(evidence: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source_id": evidence.get("source_id"),
        "source_title": evidence.get("source_title"),
        "doi": evidence.get("doi"),
        "url": evidence.get("url"),
    }


def evidence_assessment_from_input(
    evidence: Dict[str, Any], claim_ids: List[int],
) -> EvidenceAssessment:
    source_reference = evidence_source_reference(evidence)
    source_reference_present = bool(
        evidence.get("source_id") or evidence.get("doi") or evidence.get("url")
    )
    excerpt_present = bool(evidence.get("excerpt"))
    flags = [
        evidence["relation"],
        evidence["evidence_type"],
    ]
    if evidence.get("confidence") is not None:
        confidence = float(evidence["confidence"])
        if confidence >= EVIDENCE_CONFIDENCE_HIGH_THRESHOLD:
            flags.append("high_confidence")
        elif confidence >= EVIDENCE_CONFIDENCE_MEDIUM_THRESHOLD:
            flags.append("medium_confidence")
        else:
            flags.append("low_confidence")
    if source_reference_present:
        flags.append("source_reference_present")
    if excerpt_present:
        flags.append("excerpt_present")
    if claim_ids:
        flags.append("linked_to_claim")
    if len(claim_ids) > 1:
        flags.append("linked_to_multiple_claims")

    required_fields_present = all([
        source_reference_present,
        bool(evidence.get("relation")),
        bool(evidence.get("evidence_type")),
        excerpt_present,
    ])
    if required_fields_present:
        completeness = "complete"
    elif not source_reference_present or not evidence.get("relation") or not evidence.get("evidence_type"):
        completeness = "insufficient_metadata"
    else:
        completeness = "partial"

    return EvidenceAssessment(
        evidence_id=evidence["id"],
        claim_ids=sorted(set(claim_ids)),
        source_id=evidence.get("source_id"),
        source_title=evidence.get("source_title", ""),
        evidence_type=evidence["evidence_type"],
        relation=evidence["relation"],
        confidence=evidence.get("confidence"),
        source_reference=source_reference,
        excerpt_present=excerpt_present,
        traceability={
            "evidence_id": evidence["id"],
            "claim_ids": sorted(set(claim_ids)),
            "source_id": evidence.get("source_id"),
            "source_location": {
                "page_start": evidence.get("source_page_start"),
                "page_end": evidence.get("source_page_end"),
                "section": evidence.get("source_section"),
                "paragraph": evidence.get("source_paragraph"),
                "locator": evidence.get("source_locator"),
                "status": evidence.get("source_location_status") or "missing",
                "method": evidence.get("source_location_method"),
                "recorded_at": evidence.get("source_location_recorded_at"),
            },
        },
        assessment_flags=flags,
        completeness=completeness,
    )


def evidence_assessments_from_input(
    council_input: CouncilInputContract,
) -> List[EvidenceAssessment]:
    claim_ids_by_evidence: Dict[int, List[int]] = {
        evidence["id"]: [] for evidence in council_input.evidence
    }
    for claim in council_input.claims:
        for evidence_id in claim.get("evidence_ids", []):
            if evidence_id in claim_ids_by_evidence:
                claim_ids_by_evidence[evidence_id].append(claim["id"])
    return [
        evidence_assessment_from_input(
            evidence,
            claim_ids_by_evidence[evidence["id"]],
        )
        for evidence in council_input.evidence
    ]


def source_key_for_evidence(evidence: Dict[str, Any]) -> str:
    doi = normalize_doi(evidence.get("doi"))
    if doi:
        return f"doi:{doi}"
    if evidence.get("source_id"):
        return f"source_id:{evidence['source_id']}"
    if evidence.get("url"):
        return f"url:{evidence['url'].strip().rstrip('/').lower()}"
    return f"evidence:{evidence['id']}"


def normalized_url(value: str | None) -> str:
    return value.strip().rstrip("/").lower() if value else ""


def search_result_matches(
    evidence: Dict[str, Any], search_result: Dict[str, Any],
) -> bool:
    evidence_doi = normalize_doi(evidence.get("doi"))
    result_doi = normalize_doi(search_result.get("doi"))
    if evidence_doi and result_doi:
        return evidence_doi == result_doi
    if evidence.get("source_id") and search_result.get("source_id"):
        return evidence["source_id"] == search_result["source_id"]
    if evidence.get("url") and search_result.get("url"):
        return normalized_url(evidence["url"]) == normalized_url(search_result["url"])
    return normalize_title(evidence.get("source_title")) == normalize_title(search_result.get("title"))


def search_candidates_from_input(council_input: CouncilInputContract) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for search in council_input.search_history.get("items", []):
        try:
            results = json.loads(search.get("results", "[]"))
        except (TypeError, json.JSONDecodeError):
            continue
        for result in results:
            candidates.append({
                "search_id": search.get("id"),
                "source": result.get("source"),
                "result": result,
            })
    return candidates


def external_provenance_from_result(
    result: ExternalProviderResult,
    verification_type: str,
) -> ExternalProvenance:
    return ExternalProvenance(
        provider=result.provider,
        provider_record=result.provider_record,
        checked_at=result.checked_at,
        request_target=result.request_target,
        verification_type=verification_type,
        status=result.status,
        error=result.error,
    )


def external_finding(
    result: ExternalProviderResult,
    finding_type: str,
    verification_type: str,
    message: str,
    evidence: Dict[str, Any] | None = None,
) -> VerificationFinding:
    return VerificationFinding(
        finding_type=finding_type,
        status=("failed" if result.status == "not_found" else result.status),
        provider=result.provider,
        message=message,
        evidence=evidence or {},
        provenance=external_provenance_from_result(result, verification_type),
    )


def crossref_bibliographic_finding(
    evidence: Dict[str, Any],
    result: ExternalProviderResult,
) -> VerificationFinding:
    metadata = result.metadata
    fields: Dict[str, str] = {}
    evidence_doi = normalize_doi(evidence.get("doi"))
    fields["doi"] = "matched" if evidence_doi and evidence_doi == metadata.get("doi") else "mismatched"
    if evidence.get("source_title") and metadata.get("title"):
        fields["title"] = (
            "matched"
            if normalize_title(evidence["source_title"]) == normalize_title(metadata["title"])
            else "mismatched"
        )
    else:
        fields["title"] = "not_available"
    evidence_authors = {normalize_title(author) for author in evidence.get("authors", [])}
    metadata_authors = {normalize_title(author) for author in metadata.get("authors", [])}
    if evidence_authors and metadata_authors:
        fields["authors"] = "matched" if evidence_authors == metadata_authors else "mismatched"
    else:
        fields["authors"] = "not_available"
    if evidence.get("year") is not None and metadata.get("year") is not None:
        fields["year"] = "matched" if evidence["year"] == metadata["year"] else "mismatched"
    else:
        fields["year"] = "not_available"
    status = "passed" if result.status == "passed" and all(value != "mismatched" for value in fields.values()) else "failed"
    return external_finding(
        result,
        "bibliographic_match",
        "bibliographic_metadata",
        "Crossref metadata was compared with local source metadata.",
        {"fields": fields, "crossref_metadata": metadata},
    ).model_copy(update={"status": status})


def source_verification_from_group(
    evidence_items: List[Dict[str, Any]],
    claim_ids: List[int],
    search_candidates: List[Dict[str, Any]],
    crossref_client: CrossrefClient | None = None,
    retraction_client: RetractionClient | None = None,
) -> SourceVerification:
    evidence_items = sorted(evidence_items, key=lambda item: item["id"])
    primary = evidence_items[0]
    source_key = source_key_for_evidence(primary)
    evidence_ids = [item["id"] for item in evidence_items]
    source_ids = sorted({item["source_id"] for item in evidence_items if item.get("source_id")})
    matching_candidates = [
        candidate for candidate in search_candidates
        if any(search_result_matches(item, candidate["result"]) for item in evidence_items)
    ]
    checks: List[VerificationCheck] = []

    checks.append(VerificationCheck(
        name="source_record",
        status="passed",
        evidence="A source record is present in workspace evidence metadata.",
        provenance=[f"evidence:{evidence_id}" for evidence_id in evidence_ids],
        reference={"evidence_ids": evidence_ids},
    ))
    title_present = bool(primary.get("source_title"))
    checks.append(VerificationCheck(
        name="title_presence",
        status="passed" if title_present else "failed",
        evidence="Source title is present." if title_present else "Source title is missing.",
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"evidence_ids": evidence_ids},
    ))
    reference_present = bool(primary.get("source_id") or primary.get("doi") or primary.get("url"))
    checks.append(VerificationCheck(
        name="source_reference_presence",
        status="passed" if reference_present else "failed",
        evidence="At least one source reference is present." if reference_present else "No source reference is present.",
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"source_id": primary.get("source_id"), "doi": primary.get("doi"), "url": primary.get("url")},
    ))

    doi = primary.get("doi")
    doi_present = bool(doi)
    checks.append(VerificationCheck(
        name="doi_presence",
        status="passed" if doi_present else "not_checked",
        evidence="DOI is present in source metadata." if doi_present else "DOI is not available in source metadata.",
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"doi": doi},
    ))
    doi_format_valid = bool(doi and DOI_PATTERN.match(normalize_doi(doi)))
    checks.append(VerificationCheck(
        name="doi_format",
        status="passed" if doi_format_valid else ("failed" if doi_present else "not_checked"),
        evidence="DOI has a plausible DOI format." if doi_format_valid else (
            "DOI is present but does not match the local format check." if doi_present
            else "DOI format was not checked because DOI is unavailable."
        ),
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"doi": doi},
    ))

    url = primary.get("url")
    parsed_url = urlparse(url) if url else None
    url_valid = bool(parsed_url and parsed_url.scheme in {"http", "https"} and parsed_url.netloc)
    checks.append(VerificationCheck(
        name="url_format",
        status="passed" if url_valid else ("failed" if url else "not_checked"),
        evidence="URL has an HTTP(S) reference format." if url_valid else (
            "URL is present but does not match the local format check." if url
            else "URL was not checked because it is unavailable."
        ),
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"url": url},
    ))

    authors_present = bool(primary.get("authors"))
    checks.append(VerificationCheck(
        name="authors_presence",
        status="passed" if authors_present else "not_checked",
        evidence="Au٨thor metadata is present." if authors_present else "Author metadata is unavailable.",
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"authors": primary.get("authors", [])},
    ))
    year_present = primary.get("year") is not None
    checks.append(VerificationCheck(
        name="publication_year_presence",
        status="passed" if year_present else "not_checked",
        evidence="Publication year is present." if year_present else "Publication year is unavailable.",
        provenance=[f"evidence:{evidence_ids[0]}"],
        reference={"year": primary.get("year")},
    ))

    metadata_consistent = all(
        normalize_title(item.get("source_title")) == normalize_title(primary.get("source_title"))
        and (
            item.get("year") is None
            or primary.get("year") is None
            or item.get("year") == primary.get("year")
        )
        for item in evidence_items
    )
    if matching_candidates:
        bibliographic_matches = [
            candidate for candidate in matching_candidates
            if normalize_title(candidate["result"].get("title")) == normalize_title(primary.get("source_title"))
            and (
                candidate["result"].get("year") is None
                or primary.get("year") is None
                or candidate["result"].get("year") == primary.get("year")
            )
        ]
        bibliographic_status = "passed" if metadata_consistent and bibliographic_matches else "failed"
        bibliographic_evidence = (
            "Title and available year metadata match indexed search metadata."
            if bibliographic_status == "passed"
            else "Available title or year metadata does not match indexed search metadata."
        )
        bibliographic_provenance = [
            f"search:{candidate['search_id']}:{candidate['source']}"
            for candidate in matching_candidates
        ]
    else:
        bibliographic_status = "not_checked"
        bibliographic_evidence = "No matching local search metadata is available for comparison."
        bibliographic_provenance = []
    checks.append(VerificationCheck(
        name="bibliographic_match",
        status=bibliographic_status,
        evidence=bibliographic_evidence,
        provenance=bibliographic_provenance,
        reference={"evidence_ids": evidence_ids},
    ))
    indexing_status = "passed" if matching_candidates else "not_checked"
    checks.append(VerificationCheck(
        name="indexing_provenance",
        status=indexing_status,
        evidence=(
            "Matching local search provenance is available."
            if matching_candidates
            else "No local indexing provenance is available."
        ),
        provenance=[
            f"search:{candidate['search_id']}:{candidate['source']}"
            for candidate in matching_candidates
        ],
        reference={"providers": sorted({candidate["source"] for candidate in matching_candidates if candidate["source"]})},
    ))
    source_locations = [source_location_trace(item) for item in evidence_items]
    checks.append(VerificationCheck(
        name="passage_locator",
        status=(
            "passed" if any(item["status"] == "locator_present" for item in source_locations)
            else "not_available"
        ),
        evidence=(
            "A passage locator is recorded; excerpt-to-source content matching has not been performed."
            if any(item["status"] == "locator_present" for item in source_locations)
            else "No passage locator is recorded. DOI and URL identify a source, not a passage."
        ),
        provenance=[f"evidence:{item['evidence_id']}:source_location" for item in source_locations],
        reference={"evidence_locations": source_locations},
    ))
    checks.extend([
        VerificationCheck(
            name="retraction_status",
            status="not_checked",
            evidence="No retraction verification mechanism is available in the current system.",
            provenance=[],
        ),
        VerificationCheck(
            name="correction_status",
            status="not_checked",
            evidence="No correction verification mechanism is available in the current system.",
            provenance=[],
        ),
    ])

    external_findings: List[VerificationFinding] = []
    external_provenance: List[ExternalProvenance] = []
    external_metadata_result: ExternalProviderResult | None = None
    if primary.get("doi") and crossref_client is not None:
        external_metadata_result = crossref_client.fetch(primary["doi"])
        external_findings.append(external_finding(
            external_metadata_result,
            "doi_metadata",
            "doi_metadata",
            (
                "Crossref returned a DOI metadata record."
                if external_metadata_result.status == "passed"
                else external_metadata_result.error or "Crossref did not verify DOI metadata."
            ),
            {"raw_doi": primary.get("doi"), "canonical_doi": normalize_doi(primary.get("doi"))},
        ))
        if external_metadata_result.status == "passed":
            external_findings.append(crossref_bibliographic_finding(primary, external_metadata_result))
        external_findings.append(VerificationFinding(
            finding_type="doi_resolution",
            status="not_checked",
            provider="DOI resolver disabled",
            message="Direct DOI resolution is disabled; only Crossref metadata was requested.",
            evidence={"canonical_doi": normalize_doi(primary.get("doi"))},
            provenance=ExternalProvenance(
                provider="DOI resolver disabled",
                provider_record="DOI landing page",
                checked_at=None,
                request_target=None,
                verification_type="doi_resolution",
                status="not_checked",
                error="Direct URL resolution is disabled to prevent SSRF.",
            ),
        ))
        external_provenance.extend([
            finding.provenance
            for finding in external_findings
            if finding.provenance.provider == "Crossref"
        ])
    if primary.get("doi") and retraction_client is not None:
        retraction_result = retraction_client.check(primary["doi"])
        external_findings.append(external_finding(
            retraction_result,
            "retraction",
            "retraction_status",
            retraction_result.error or "Retraction status was checked.",
            {"canonical_doi": normalize_doi(primary.get("doi"))},
        ))
        external_provenance.append(external_provenance_from_result(retraction_result, "retraction_status"))
        external_findings.append(external_finding(
            retraction_result,
            "correction",
            "correction_status",
            retraction_result.error or "Correction status was checked.",
            {"canonical_doi": normalize_doi(primary.get("doi"))},
        ))

    failed_checks = {check.name for check in checks if check.status == "failed"}
    if not title_present or not reference_present:
        verification_status = "insufficiently_verified"
    elif failed_checks:
        verification_status = "partially_verified"
    elif matching_candidates and bibliographic_status == "passed":
        verification_status = "verified"
    else:
        verification_status = "partially_verified"
    if external_metadata_result is not None:
        if external_metadata_result.status == "not_found":
            verification_status = "unverified"
        elif external_metadata_result.status == "not_checked":
            verification_status = "partially_verified"
        elif any(
            finding.finding_type == "bibliographic_match" and finding.status == "failed"
            for finding in external_findings
        ):
            verification_status = "partially_verified"
        elif any(
            finding.finding_type == "bibliographic_match" and finding.status == "passed"
            for finding in external_findings
        ):
            verification_status = "verified"

    flags = ["source_record_present"]
    if doi_present:
        flags.append("doi_present")
    if doi_format_valid:
        flags.append("doi_format_valid")
    if authors_present:
        flags.append("authors_present")
    if year_present:
        flags.append("year_present")
    if matching_candidates:
        flags.append("indexing_provenance_present")
    if bibliographic_status == "passed":
        flags.append("bibliographic_match")
    if bibliographic_status == "failed":
        flags.append("bibliographic_mismatch")
    if not reference_present:
        flags.append("source_reference_missing")
    if not doi_present:
        flags.append("doi_not_available")
    flags.extend(["retraction_not_checked", "correction_not_checked"])

    return SourceVerification(
        source_key=source_key,
        source_id=primary.get("source_id"),
        title=primary.get("source_title", ""),
        authors=primary.get("authors", []),
        year=primary.get("year"),
        doi=primary.get("doi"),
        url=primary.get("url"),
        evidence_ids=evidence_ids,
        claim_ids=sorted(set(claim_ids)),
        verification_status=verification_status,
        verification_checks=checks,
        verification_findings=external_findings,
        external_provenance=external_provenance,
        verification_flags=flags,
        traceability={
            "source_key": source_key,
            "evidence_ids": evidence_ids,
            "claim_ids": sorted(set(claim_ids)),
            "source_ids": source_ids,
            "evidence_locations": source_locations,
            "passage_content_verification": "not_performed",
            "search_provenance": [
                f"search:{candidate['search_id']}:{candidate['source']}"
                for candidate in matching_candidates
            ],
        },
    )


def source_verifications_from_input(
    council_input: CouncilInputContract,
    crossref_client: CrossrefClient | None = None,
    retraction_client: RetractionClient | None = None,
) -> List[SourceVerification]:
    assessments = evidence_assessments_from_input(council_input)
    claim_ids_by_evidence = {
        assessment.evidence_id: assessment.claim_ids for assessment in assessments
    }
    evidence_groups: Dict[str, List[Dict[str, Any]]] = {}
    for evidence in council_input.evidence:
        evidence_groups.setdefault(source_key_for_evidence(evidence), []).append(evidence)
    search_candidates = search_candidates_from_input(council_input)
    verifications = [
        source_verification_from_group(
            evidence_items,
            sorted({
                claim_id
                for evidence in evidence_items
                for claim_id in claim_ids_by_evidence.get(evidence["id"], [])
            }),
            search_candidates,
            crossref_client,
            retraction_client,
        )
        for evidence_items in evidence_groups.values()
    ]
    return sorted(verifications, key=lambda item: item.source_key)


def source_verification_response(
    user_id: int, workspace_id: int,
) -> SourceVerificationResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    sources = source_verifications_from_input(
        council_input,
        crossref_client=CrossrefClient(),
        retraction_client=RetractionClient(),
    )
    return SourceVerificationResponse(
        workspace_id=workspace_id,
        sources=sources,
        summary={
            "total": len(sources),
            "verified": sum(item.verification_status == "verified" for item in sources),
            "partially_verified": sum(item.verification_status == "partially_verified" for item in sources),
            "insufficiently_verified": sum(
                item.verification_status == "insufficiently_verified" for item in sources
            ),
            "unverified": sum(item.verification_status == "unverified" for item in sources),
        },
    )


def evidence_quality_from_input(
    council_input: CouncilInputContract,
    crossref_client: CrossrefClient | None = None,
    retraction_client: RetractionClient | None = None,
) -> List[EvidenceQualityAssessment]:
    evidence_assessments = evidence_assessments_from_input(council_input)
    source_verifications = source_verifications_from_input(
        council_input,
        crossref_client=crossref_client,
        retraction_client=retraction_client,
    )
    source_by_key = {item.source_key: item for item in source_verifications}
    results: List[EvidenceQualityAssessment] = []

    for evidence, assessment in zip(council_input.evidence, evidence_assessments):
        source_key = source_key_for_evidence(evidence)
        source_verification = source_by_key.get(source_key)
        source_reference_present = bool(
            evidence.get("source_id") or evidence.get("doi") or evidence.get("url")
        )
        title_present = bool(evidence.get("source_title"))
        excerpt_present = bool(evidence.get("excerpt"))
        if (evidence.get("source_id") or evidence.get("doi")) and title_present:
            traceability_status = "strong"
        elif source_reference_present or title_present:
            traceability_status = "partial"
        else:
            traceability_status = "insufficient"

        if not assessment.claim_ids:
            linkage_status = "unlinked"
        elif len(assessment.claim_ids) > 1:
            linkage_status = "linked_to_multiple_claims"
        else:
            linkage_status = "linked_to_claim"

        findings = [
            EvidenceQualityFinding(
                dimension="traceability",
                status="passed" if traceability_status == "strong" else "failed" if traceability_status == "insufficient" else "not_available",
                value=traceability_status,
                message="Evidence has a traceable source reference and title." if traceability_status == "strong" else "Source traceability is partial or insufficient.",
                provenance=[f"evidence:{evidence['id']}", *( [f"source_verification:{source_key}"] if source_verification else [] )],
            ),
            EvidenceQualityFinding(
                dimension="claim_linkage",
                status="passed" if assessment.claim_ids else "not_available",
                value=linkage_status,
                message="Evidence is linked to recorded Claim IDs." if assessment.claim_ids else "Evidence is not linked to a Claim.",
                provenance=[f"claim_evidence:{claim_id}:{evidence['id']}" for claim_id in assessment.claim_ids] or [f"evidence:{evidence['id']}"],
            ),
            EvidenceQualityFinding(
                dimension="relation_explicitness",
                status="passed",
                value=evidence["relation"],
                message="Relation is explicitly recorded in the Evidence model.",
                provenance=[f"evidence:{evidence['id']}:relation"],
            ),
            EvidenceQualityFinding(
                dimension="evidence_type",
                status="passed",
                value=evidence["evidence_type"],
                message="Evidence type is explicitly recorded; it is not treated as a quality ranking.",
                provenance=[f"evidence:{evidence['id']}:evidence_type"],
            ),
            EvidenceQualityFinding(
                dimension="directness",
                status="not_assessed",
                value="not_assessable",
                message="Directness cannot be established from the current metadata without inference.",
                provenance=[f"evidence:{evidence['id']}", *([f"claim_evidence:{claim_id}:{evidence['id']}" for claim_id in assessment.claim_ids])],
            ),
            EvidenceQualityFinding(
                dimension="study_design",
                status="not_available",
                value=None,
                message="Study design is not available in the current Evidence model.",
                provenance=[f"evidence:{evidence['id']}:metadata"],
            ),
            EvidenceQualityFinding(
                dimension="sample_population_context",
                status="not_available",
                value=None,
                message="Sample, population, and context are not available in the current Evidence model.",
                provenance=[f"evidence:{evidence['id']}:metadata"],
            ),
            EvidenceQualityFinding(
                dimension="effect_size",
                status="not_assessed",
                value="not_assessed",
                message="Effect size extraction is outside Evidence Quality v0.1.",
                provenance=[f"evidence:{evidence['id']}:excerpt" if excerpt_present else f"evidence:{evidence['id']}"],
            ),
            EvidenceQualityFinding(
                dimension="bias",
                status="not_assessed",
                value="not_assessed",
                message="Bias is not assessed because structured methodological data is unavailable.",
                provenance=[f"evidence:{evidence['id']}:metadata"],
            ),
            EvidenceQualityFinding(
                dimension="source_locator",
                status="passed" if source_location_trace(evidence)["status"] == "locator_present" else "not_available",
                value=source_location_trace(evidence),
                message=(
                    "A source passage locator is recorded; excerpt-to-source content matching has not been performed."
                    if source_location_trace(evidence)["status"] == "locator_present"
                    else "No source passage locator is recorded; DOI and URL are bibliographic references, not passage locators."
                ),
                provenance=[f"evidence:{evidence['id']}:source_location"],
            ),
            EvidenceQualityFinding(
                dimension="confidence",
                status="passed" if evidence.get("confidence") is not None else "not_available",
                value=evidence.get("confidence"),
                message="Recorded confidence value is reported as metadata only." if evidence.get("confidence") is not None else "Confidence was not provided.",
                provenance=[f"evidence:{evidence['id']}:confidence"],
            ),
        ]
        if source_verification:
            findings.append(EvidenceQualityFinding(
                dimension="source_verification",
                status="passed" if source_verification.verification_status == "verified" else "not_available" if source_verification.verification_status == "partially_verified" else "failed",
                value=source_verification.verification_status,
                message="Source verification status is included as source metadata context, not evidence quality.",
                provenance=[f"source_verification:{source_key}"],
            ))

        missing_information = [
            "study_design",
            "sample_size",
            "population",
            "context",
            "effect_size",
            "bias_assessment",
        ]
        if not source_reference_present:
            missing_information.append("source_reference")
        if not excerpt_present:
            missing_information.append("excerpt")

        if not assessment.claim_ids or traceability_status == "insufficient":
            quality_status = "insufficient_information"
        elif traceability_status == "strong" and excerpt_present:
            quality_status = "assessable"
        else:
            quality_status = "partially_assessable"

        results.append(EvidenceQualityAssessment(
            evidence_id=evidence["id"],
            claim_ids=assessment.claim_ids,
            source_key=source_key,
            source_verification_status=source_verification.verification_status if source_verification else None,
            source_verification_findings=source_verification.verification_findings if source_verification else [],
            quality_assessment_status=quality_status,
            traceability_status=traceability_status,
            linkage_status=linkage_status,
            relation=evidence["relation"],
            evidence_type=evidence["evidence_type"],
            confidence=evidence.get("confidence"),
            confidence_status="recorded" if evidence.get("confidence") is not None else "not_provided",
            findings=findings,
            missing_information=missing_information,
            traceability={
                "evidence_id": evidence["id"],
                "claim_ids": assessment.claim_ids,
                "source_key": source_key,
                "source_ids": [evidence["source_id"]] if evidence.get("source_id") else [],
                "source_verification_key": source_key if source_verification else None,
            },
        ))
    return results


def evidence_quality_response(
    user_id: int, workspace_id: int,
) -> EvidenceQualityResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    assessments = evidence_quality_from_input(
        council_input,
        crossref_client=CrossrefClient(),
        retraction_client=RetractionClient(),
    )
    unlinked = [item for item in assessments if item.linkage_status == "unlinked"]
    return EvidenceQualityResponse(
        workspace_id=workspace_id,
        assessments=[item for item in assessments if item.linkage_status != "unlinked"],
        unlinked_evidence=unlinked,
        summary={
            "total": len(assessments),
            "assessable": sum(item.quality_assessment_status == "assessable" for item in assessments),
            "partially_assessable": sum(item.quality_assessment_status == "partially_assessable" for item in assessments),
            "insufficient_information": sum(item.quality_assessment_status == "insufficient_information" for item in assessments),
            "unlinked_evidence": len(unlinked),
        },
    )


def build_evidence_extraction(
    evidence_id: int,
    claim_ids: List[int],
    dimension: str,
    extracted_value: Any = None,
    extraction_method: Literal["manual", "ai"] = "manual",
    extraction_confidence: float | None = None,
    source_location: ExtractionSourceLocation | None = None,
    raw_input_reference: ExtractionRawInputReference | None = None,
    verification_state: Literal["not_verified", "verified", "rejected", "needs_review"] = "not_verified",
    human_review_state: Literal["not_reviewed", "approved", "rejected", "needs_review"] | None = None,
    source_id: str | None = None,
    created_at: str = "not_available",
) -> EvidenceExtraction:
    resolved_review_state = human_review_state or (
        "needs_review" if extraction_method == "ai" else "not_reviewed"
    )
    location = source_location or ExtractionSourceLocation(status="not_available")
    raw_reference = raw_input_reference or ExtractionRawInputReference(
        reference_type="not_available",
        reference=None,
        status="not_available",
    )
    return EvidenceExtraction(
        extraction_id=f"extraction:evidence:{evidence_id}:dimension:{dimension}",
        evidence_id=evidence_id,
        claim_ids=sorted(set(claim_ids)),
        dimension=dimension,
        extracted_value=extracted_value,
        extraction_method=extraction_method,
        extraction_confidence=extraction_confidence,
        extraction_confidence_status=(
            "recorded" if extraction_confidence is not None else "not_provided"
        ),
        source_location=location,
        raw_input_reference=raw_reference,
        verification_state=verification_state,
        human_review_state=resolved_review_state,
        provenance=ExtractionProvenance(
            source_type="evidence",
            source_id=source_id,
            evidence_id=evidence_id,
            source_location=location,
            extraction_method=extraction_method,
            created_at=created_at,
        ),
    )


def council_analysis_from_input(council_input: CouncilInputContract) -> CouncilAnalysis:
    critic_by_claim = {item["claim_id"]: item for item in council_input.critic}
    evidence_assessments = evidence_assessments_from_input(council_input)
    assessments_by_id = {item.evidence_id: item for item in evidence_assessments}
    conflicts = conflict_analysis_from_input(council_input)
    analyses: List[ClaimAnalysis] = []

    for claim in council_input.claims:
        claim_id = claim["id"]
        claim_evidence = claim.get("evidence", [])
        evidence_ids_by_relation = {
            "supporting": [item["id"] for item in claim_evidence if item.get("relation") == "supporting"],
            "contradicting": [item["id"] for item in claim_evidence if item.get("relation") == "contradicting"],
            "uncertain": [item["id"] for item in claim_evidence if item.get("relation") == "uncertain"],
        }
        evidence_types = {item.get("evidence_type") for item in claim_evidence}
        confidence_values = [
            item["confidence"] for item in claim_evidence if item.get("confidence") is not None
        ]
        critic = critic_by_claim.get(claim_id, {"audit_status": "unsupported"})
        flags: List[str] = []
        if not claim_evidence:
            flags.append("no_evidence")
        if evidence_ids_by_relation["supporting"]:
            flags.append("supporting_evidence_present")
        if evidence_ids_by_relation["contradicting"]:
            flags.append("contradicting_evidence_present")
        if evidence_ids_by_relation["uncertain"]:
            flags.append("uncertain_evidence_present")
        if "abstract" in evidence_types and "full_text" not in evidence_types:
            flags.append("abstract_only")
        if "full_text" in evidence_types:
            flags.append("full_text_present")
        if any(float(value) < 0.4 for value in confidence_values):
            flags.append("low_confidence")
        if evidence_ids_by_relation["supporting"] and evidence_ids_by_relation["contradicting"]:
            flags.append("conflicting_evidence")

        related_claim_ids = sorted({
            relation["target_claim_id"] if relation["source_claim_id"] == claim_id else relation["source_claim_id"]
            for relation in claim.get("relations", [])
        })
        if related_claim_ids:
            flags.append("related_claims_present")

        claim_assessments = [
            assessments_by_id[item["id"]]
            for item in claim_evidence
            if item["id"] in assessments_by_id
        ]
        completeness_summary = {
            "complete": sum(item.completeness == "complete" for item in claim_assessments),
            "partial": sum(item.completeness == "partial" for item in claim_assessments),
            "insufficient_metadata": sum(
                item.completeness == "insufficient_metadata" for item in claim_assessments
            ),
        }
        claim_conflicts = [
            conflict for conflict in conflicts if claim_id in conflict.claim_ids
        ]

        analyses.append(ClaimAnalysis(
            claim_id=claim_id,
            claim_text=claim["claim_text"],
            critic_status=critic["audit_status"],
            supporting_evidence_ids=evidence_ids_by_relation["supporting"],
            contradicting_evidence_ids=evidence_ids_by_relation["contradicting"],
            uncertain_evidence_ids=evidence_ids_by_relation["uncertain"],
            related_claim_ids=related_claim_ids,
            evidence_count=len(claim_evidence),
            supporting_count=len(evidence_ids_by_relation["supporting"]),
            contradicting_count=len(evidence_ids_by_relation["contradicting"]),
            uncertain_count=len(evidence_ids_by_relation["uncertain"]),
            evidence_assessments=claim_assessments,
            evidence_completeness_summary=completeness_summary,
            conflict_count=len(claim_conflicts),
            conflicts=claim_conflicts,
            conflict_types=sorted({item.conflict_type for item in claim_conflicts}),
            analysis_flags=flags,
        ))

    return CouncilAnalysis(
        claims=analyses,
        evidence=evidence_assessments,
        conflicts=conflicts,
    )


def evidence_assessment_response(
    user_id: int, workspace_id: int,
) -> EvidenceAssessmentResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    assessments = evidence_assessments_from_input(council_input)
    return EvidenceAssessmentResponse(
        workspace_id=workspace_id,
        assessments=assessments,
        summary={
            "evidence_count": len(assessments),
            "complete_count": sum(item.completeness == "complete" for item in assessments),
            "partial_count": sum(item.completeness == "partial" for item in assessments),
            "insufficient_metadata_count": sum(
                item.completeness == "insufficient_metadata" for item in assessments
            ),
        },
    )


def conflict_analysis_from_input(
    council_input: CouncilInputContract,
) -> List[ConflictAnalysis]:
    workspace_id = council_input.workspace["id"]
    evidence_by_id = {item["id"]: item for item in council_input.evidence}
    evidence_conflicts: Dict[int, Dict[str, List[int]]] = {}
    for claim in council_input.claims:
        claim_id = claim["id"]
        supporting_ids = sorted(
            item["id"]
            for item in claim.get("evidence", [])
            if item.get("relation") == "supporting"
        )
        contradicting_ids = sorted(
            item["id"]
            for item in claim.get("evidence", [])
            if item.get("relation") == "contradicting"
        )
        if supporting_ids and contradicting_ids:
            evidence_conflicts[claim_id] = {
                "supporting": supporting_ids,
                "contradicting": contradicting_ids,
            }

    contradicting_relations = [
        relation
        for relation in council_input.claim_relations
        if relation.get("relation") == "contradicts"
    ]
    mixed_relation_ids: set[int] = set()
    mixed_claim_ids: set[int] = set()
    conflicts: List[ConflictAnalysis] = []

    for claim_id, evidence_conflict in evidence_conflicts.items():
        for relation in contradicting_relations:
            relation_claim_ids = {
                relation["source_claim_id"],
                relation["target_claim_id"],
            }
            if claim_id not in relation_claim_ids:
                continue
            relation_id = relation["id"]
            mixed_relation_ids.add(relation_id)
            mixed_claim_ids.add(claim_id)
            evidence_ids = sorted(
                evidence_conflict["supporting"] + evidence_conflict["contradicting"]
            )
            source_ids = sorted({
                evidence_by_id[evidence_id]["source_id"]
                for evidence_id in evidence_ids
                if evidence_by_id[evidence_id].get("source_id")
            })
            conflicts.append(ConflictAnalysis(
                conflict_id=(
                    f"mixed_conflict:claim:{claim_id}:relation:{relation_id}:"
                    f"supporting:{','.join(map(str, evidence_conflict['supporting']))}:"
                    f"contradicting:{','.join(map(str, evidence_conflict['contradicting']))}"
                ),
                conflict_type="mixed_conflict",
                workspace_id=workspace_id,
                claim_ids=sorted(relation_claim_ids),
                evidence_ids=evidence_ids,
                relation_ids=[relation_id],
                supporting_evidence_ids=evidence_conflict["supporting"],
                contradicting_evidence_ids=evidence_conflict["contradicting"],
                source_ids=source_ids,
                description_structural=(
                    "The claim has supporting and contradicting evidence and is part "
                    "of a contradicts claim relation."
                ),
                traceability={
                    "claim_ids": sorted(relation_claim_ids),
                    "evidence_ids": evidence_ids,
                    "relation_ids": [relation_id],
                    "source_ids": source_ids,
                },
            ))

    for claim_id, evidence_conflict in evidence_conflicts.items():
        if claim_id in mixed_claim_ids:
            continue
        evidence_ids = sorted(
            evidence_conflict["supporting"] + evidence_conflict["contradicting"]
        )
        source_ids = sorted({
            evidence_by_id[evidence_id]["source_id"]
            for evidence_id in evidence_ids
            if evidence_by_id[evidence_id].get("source_id")
        })
        conflicts.append(ConflictAnalysis(
            conflict_id=(
                f"evidence_conflict:claim:{claim_id}:"
                f"supporting:{','.join(map(str, evidence_conflict['supporting']))}:"
                f"contradicting:{','.join(map(str, evidence_conflict['contradicting']))}"
            ),
            conflict_type="evidence_conflict",
            workspace_id=workspace_id,
            claim_ids=[claim_id],
            evidence_ids=evidence_ids,
            supporting_evidence_ids=evidence_conflict["supporting"],
            contradicting_evidence_ids=evidence_conflict["contradicting"],
            source_ids=source_ids,
            description_structural=(
                "The claim has both supporting and contradicting evidence."
            ),
            traceability={
                "claim_ids": [claim_id],
                "evidence_ids": evidence_ids,
                "supporting_evidence_ids": evidence_conflict["supporting"],
                "contradicting_evidence_ids": evidence_conflict["contradicting"],
                "source_ids": source_ids,
            },
        ))

    for relation in contradicting_relations:
        if relation["id"] in mixed_relation_ids:
            continue
        conflicts.append(ConflictAnalysis(
            conflict_id=f"claim_relation_conflict:relation:{relation['id']}",
            conflict_type="claim_relation_conflict",
            workspace_id=workspace_id,
            claim_ids=sorted({relation["source_claim_id"], relation["target_claim_id"]}),
            relation_ids=[relation["id"]],
            description_structural="A contradicts relation exists between two claims.",
            traceability={
                "relation_ids": [relation["id"]],
                "source_claim_id": relation["source_claim_id"],
                "target_claim_id": relation["target_claim_id"],
                "relation": relation["relation"],
            },
        ))

    return sorted(conflicts, key=lambda item: item.conflict_id)


def conflict_analysis_response(
    user_id: int, workspace_id: int,
) -> ConflictAnalysisResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    conflicts = conflict_analysis_from_input(council_input)
    return ConflictAnalysisResponse(
        workspace_id=workspace_id,
        conflicts=conflicts,
        summary={
            "total": len(conflicts),
            "evidence_conflicts": sum(item.conflict_type == "evidence_conflict" for item in conflicts),
            "claim_relation_conflicts": sum(
                item.conflict_type == "claim_relation_conflict" for item in conflicts
            ),
            "mixed_conflicts": sum(item.conflict_type == "mixed_conflict" for item in conflicts),
        },
    )


def decision_analysis_from_input(
    council_input: CouncilInputContract,
) -> List[DecisionAnalysis]:
    workspace_id = council_input.workspace["id"]
    evidence_assessments = evidence_assessments_from_input(council_input)
    assessments_by_id = {item.evidence_id: item for item in evidence_assessments}
    conflicts = conflict_analysis_from_input(council_input)
    decisions: List[DecisionAnalysis] = []

    for claim in council_input.claims:
        claim_id = claim["id"]
        claim_evidence = claim.get("evidence", [])
        evidence_ids = sorted(item["id"] for item in claim_evidence)
        supporting_ids = sorted(
            item["id"] for item in claim_evidence if item.get("relation") == "supporting"
        )
        contradicting_ids = sorted(
            item["id"] for item in claim_evidence if item.get("relation") == "contradicting"
        )
        uncertain_ids = sorted(
            item["id"] for item in claim_evidence if item.get("relation") == "uncertain"
        )
        claim_conflicts = [
            conflict for conflict in conflicts if claim_id in conflict.claim_ids
        ]
        conflict_ids = sorted(conflict.conflict_id for conflict in claim_conflicts)
        relation_ids = sorted({
            relation_id
            for conflict in claim_conflicts
            for relation_id in conflict.relation_ids
        })
        source_ids = sorted({
            assessments_by_id[evidence_id].source_id
            for evidence_id in evidence_ids
            if evidence_id in assessments_by_id
            and assessments_by_id[evidence_id].source_id
        })
        missing_source_evidence_ids = sorted(
            evidence_id
            for evidence_id in evidence_ids
            if evidence_id in assessments_by_id
            and "source_reference_present" not in assessments_by_id[evidence_id].assessment_flags
        )
        critic = next(
            (item for item in council_input.critic if item["claim_id"] == claim_id),
            None,
        )

        if not evidence_ids:
            decision_status = "insufficient_evidence"
            reason_code = "no_linked_evidence"
        elif claim_conflicts:
            decision_status = "conflicting"
            reason_code = "conflict_detected"
        elif not supporting_ids:
            decision_status = "unsupported"
            reason_code = "no_supporting_evidence"
        else:
            decision_status = "supporting_relation_recorded"
            reason_code = "supporting_relation_without_conflict"

        decisions.append(DecisionAnalysis(
            decision_id=f"decision:workspace:{workspace_id}:claim:{claim_id}",
            workspace_id=workspace_id,
            claim_id=claim_id,
            claim_text=claim["claim_text"],
            decision_status=decision_status,
            reason_code=reason_code,
            critic_status=critic["audit_status"] if critic else None,
            evidence_ids=evidence_ids,
            supporting_evidence_ids=supporting_ids,
            contradicting_evidence_ids=contradicting_ids,
            uncertain_evidence_ids=uncertain_ids,
            conflict_ids=conflict_ids,
            relation_ids=relation_ids,
            source_ids=source_ids,
            missing_source_evidence_ids=missing_source_evidence_ids,
            traceability={
                "workspace_id": workspace_id,
                "claim_id": claim_id,
                "evidence_ids": evidence_ids,
                "conflict_ids": conflict_ids,
                "relation_ids": relation_ids,
                "source_ids": source_ids,
                "missing_source_evidence_ids": missing_source_evidence_ids,
            },
        ))

    return decisions


def decision_analysis_response(
    user_id: int, workspace_id: int,
) -> DecisionAnalysisResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    decisions = decision_analysis_from_input(council_input)
    return DecisionAnalysisResponse(
        workspace_id=workspace_id,
        decisions=decisions,
        summary={
            "total": len(decisions),
            "insufficient_evidence": sum(
                item.decision_status == "insufficient_evidence" for item in decisions
            ),
            "unsupported": sum(item.decision_status == "unsupported" for item in decisions),
            "conflicting": sum(item.decision_status == "conflicting" for item in decisions),
            "supporting_relation_recorded": sum(
                item.decision_status == "supporting_relation_recorded" for item in decisions
            ),
        },
    )


def synthesis_status_for_decision(
    decision: DecisionAnalysis,
) -> tuple[str, str]:
    if decision.decision_status == "insufficient_evidence":
        return "insufficient_evidence", "لا تتوفر أدلة مرتبطة كافية لهذا الادعاء ضمن مساحة البحث الحالية."
    if decision.decision_status == "conflicting":
        if decision.supporting_evidence_ids:
            return (
                "supported_with_conflict",
                "تتضمن الأدلة المرتبطة بالادعاء دعمًا وأدلة متعارضة؛ لذلك يبقى التركيب غير محسوم ضمن البيانات الحالية.",
            )
        return (
            "unresolved",
            "توجد حالة تعارض مرتبطة بالادعاء دون دعم بنيوي كافٍ؛ لذلك يبقى التركيب غير محسوم.",
        )
    if decision.decision_status == "unsupported":
        return (
            "unsupported",
            "توجد أدلة مرتبطة، لكن لا يظهر دعم بنيوي لهذا الادعاء وفق العلاقات المسجلة.",
        )
    return (
        "supporting_relation_recorded",
        "سُجلت علاقة داعمة لأدلة مرتبطة بهذا الادعاء دون تعارض مسجل. هذا وصف للعلاقات المدخلة فقط، ولا يثبت صحة الادعاء أو جودة الأدلة.",
    )


def claim_synthesis_from_decision(
    decision: DecisionAnalysis,
    conflicts_by_id: Dict[str, ConflictAnalysis],
    unlinked_evidence_ids: List[int],
    evidence_by_id: Dict[int, Dict[str, Any]] | None = None,
    quote_verification_by_evidence: Dict[int, Dict[str, Any]] | None = None,
    human_review_by_claim_evidence: Dict[tuple[int, int], Dict[str, Any]] | None = None,
) -> ClaimSynthesis:
    evidence_by_id = evidence_by_id or {}
    evidence_locations = [
        evidence_traceability_record(
            evidence_by_id[evidence_id], quote_verification_by_evidence,
            human_review_by_claim_evidence, decision.claim_id,
        )
        for evidence_id in decision.evidence_ids
        if evidence_id in evidence_by_id
    ]
    synthesis_status, synthesis_statement = synthesis_status_for_decision(decision)
    inference_integrity = assess_inference_integrity(
        decision.model_dump(),
        evidence_by_id,
        quote_verification_by_evidence,
        human_review_by_claim_evidence,
    )
    limitations = ["structural_assessment_only", *inference_integrity["limitations"]]
    if not decision.evidence_ids:
        limitations.append("no_evidence")
    if decision.uncertain_evidence_ids:
        limitations.append("uncertain_evidence_present")
    if decision.conflict_ids:
        limitations.append("conflicting_evidence")
    if any(
        "claim_relation_conflict" in conflicts_by_id[conflict_id].conflict_type
        for conflict_id in decision.conflict_ids
    ):
        limitations.append("claim_relation_conflict")
    if decision.missing_source_evidence_ids:
        limitations.append("missing_source_reference")
    if unlinked_evidence_ids:
        limitations.append("unlinked_evidence_not_considered")

    return ClaimSynthesis(
        claim_id=decision.claim_id,
        claim_text=decision.claim_text,
        decision_id=decision.decision_id,
        decision_status=decision.decision_status,
        critic_status=decision.critic_status,
        supporting_evidence_ids=decision.supporting_evidence_ids,
        contradicting_evidence_ids=decision.contradicting_evidence_ids,
        uncertain_evidence_ids=decision.uncertain_evidence_ids,
        conflict_ids=decision.conflict_ids,
        relation_ids=decision.relation_ids,
        source_ids=decision.source_ids,
        synthesis_status=synthesis_status,
        synthesis_statement=synthesis_statement,
        limitations=limitations,
        inference_integrity=InferenceIntegrityAssessment.model_validate(inference_integrity),
        traceability=SynthesisTraceability(
            claim_ids=[decision.claim_id],
            decision_ids=[decision.decision_id],
            evidence_ids=decision.evidence_ids,
            evidence_locations=evidence_locations,
            conflict_ids=decision.conflict_ids,
            relation_ids=decision.relation_ids,
            source_ids=decision.source_ids,
        ),
    )


def synthesis_analysis_from_input(
    council_input: CouncilInputContract,
    user_id: int | None = None,
) -> SynthesisAnalysis:
    decisions = decision_analysis_from_input(council_input)
    conflicts = conflict_analysis_from_input(council_input)
    conflicts_by_id = {conflict.conflict_id: conflict for conflict in conflicts}
    assessments = evidence_assessments_from_input(council_input)
    evidence_by_id = {int(item["id"]): item for item in council_input.evidence}
    quote_verification_by_evidence = (
        quote_verification_trace_by_evidence(user_id, list(evidence_by_id))
        if user_id is not None else {}
    )
    human_review_by_claim_evidence = (
        human_relevance_review_trace_by_claim_evidence(user_id, decisions)
        if user_id is not None else {}
    )
    unlinked_evidence_ids = sorted(
        assessment.evidence_id
        for assessment in assessments
        if not assessment.claim_ids
    )
    claim_syntheses = [
        claim_synthesis_from_decision(
            decision, conflicts_by_id, unlinked_evidence_ids,
            evidence_by_id, quote_verification_by_evidence,
            human_review_by_claim_evidence,
        )
        for decision in decisions
    ]
    statuses = [item.synthesis_status for item in claim_syntheses]
    if not statuses or all(status == "insufficient_evidence" for status in statuses):
        overall_status = "insufficient_evidence"
    elif any(status in {"supported_with_conflict", "unresolved"} for status in statuses):
        overall_status = "unresolved"
    elif all(status == "unsupported" for status in statuses):
        overall_status = "unsupported"
    elif all(status == "supporting_relation_recorded" for status in statuses):
        overall_status = "supporting_relation_recorded"
    else:
        overall_status = "unresolved"

    decision_counts = {
        "insufficient_evidence": sum(
            item.decision_status == "insufficient_evidence" for item in decisions
        ),
        "unsupported": sum(item.decision_status == "unsupported" for item in decisions),
        "conflicting": sum(item.decision_status == "conflicting" for item in decisions),
        "supporting_relation_recorded": sum(
            item.decision_status == "supporting_relation_recorded" for item in decisions
        ),
    }
    evidence_ids = sorted({
        evidence_id
        for decision in decisions
        for evidence_id in decision.evidence_ids
    })
    conflict_ids = sorted({
        conflict_id
        for decision in decisions
        for conflict_id in decision.conflict_ids
    })
    relation_ids = sorted({
        relation_id
        for decision in decisions
        for relation_id in decision.relation_ids
    })
    source_ids = sorted({
        source_id
        for decision in decisions
        for source_id in decision.source_ids
    })
    claim_ids = [decision.claim_id for decision in decisions]
    decision_ids = [decision.decision_id for decision in decisions]
    return SynthesisAnalysis(
        synthesis_id=f"synthesis:workspace:{council_input.workspace['id']}",
        workspace_id=council_input.workspace["id"],
        research_question=council_input.workspace["research_question"],
        claim_syntheses=claim_syntheses,
        overall_status=overall_status,
        summary=SynthesisSummary(
            claim_count=len(claim_syntheses),
            evidence_count=len(council_input.evidence),
            conflict_count=len(conflicts),
            decision_counts=decision_counts,
            unlinked_evidence_ids=unlinked_evidence_ids,
        ),
        traceability=SynthesisTraceability(
            claim_ids=claim_ids,
            decision_ids=decision_ids,
            evidence_ids=evidence_ids,
            evidence_locations=[
                evidence_traceability_record(
                    evidence_by_id[evidence_id], quote_verification_by_evidence,
                    human_review_by_claim_evidence,
                )
                for evidence_id in evidence_ids
                if evidence_id in evidence_by_id
            ],
            conflict_ids=conflict_ids,
            relation_ids=relation_ids,
            source_ids=source_ids,
        ),
    )


def synthesis_analysis_response(
    user_id: int, workspace_id: int,
) -> SynthesisAnalysis:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    return synthesis_analysis_from_input(council_input, user_id)


def council_foundation_response(user_id: int, workspace_id: int) -> CouncilFoundationResponse:
    council_input = council_input_from_memory(research_memory_response(user_id, workspace_id))
    return CouncilFoundationResponse(
        input=council_input,
        analysis=council_analysis_from_input(council_input),
    )


def claim_critic_response(user_id: int, claim_id: int, conn=None) -> Dict[str, Any]:
    connection_context = get_connection() if conn is None else nullcontext(conn)
    with connection_context as conn:
        claim = conn.execute(
            "SELECT id, claim_text, status, created_at FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user_id),
        ).fetchone()
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found or not owned by user")

        evidence_rows = conn.execute(
            """
            SELECT e.* FROM evidence e
            JOIN claim_evidence ce ON ce.evidence_id = e.id
            WHERE ce.claim_id = ? AND e.user_id = ?
            ORDER BY e.id
            """,
            (claim_id, user_id),
        ).fetchall()

        relation_rows = conn.execute(
            """
            SELECT * FROM claim_relations
            WHERE user_id = ? AND (source_claim_id = ? OR target_claim_id = ?)
            ORDER BY created_at DESC
            """,
            (user_id, claim_id, claim_id),
        ).fetchall()

    evidence = [evidence_from_row(row) for row in evidence_rows]
    supporting_count = sum(1 for item in evidence if item.get("relation") == "supporting")
    contradicting_count = sum(1 for item in evidence if item.get("relation") == "contradicting")
    uncertain_count = sum(1 for item in evidence if item.get("relation") == "uncertain")
    abstract_count = sum(1 for item in evidence if item.get("evidence_type") == "abstract")
    full_text_count = sum(1 for item in evidence if item.get("evidence_type") == "full_text")
    confidence_values = [float(item["confidence"]) for item in evidence if item.get("confidence") is not None]
    average_confidence = round(sum(confidence_values) / len(confidence_values), 2) if confidence_values else 0.0
    min_confidence = min(confidence_values) if confidence_values else 0.0
    max_confidence = max(confidence_values) if confidence_values else 0.0

    issues: List[str] = []
    if not evidence:
        issues.append("لا توجد أدلة مرتبطة بهذا الادعاء.")
    if supporting_count == 0 and evidence:
        issues.append("لا توجد أدلة supporting مرتبطة بهذا الادعاء.")
    if contradicting_count > 0:
        issues.append("يوجد دليل متعارض مع هذا الادعاء.")
    if abstract_count and not full_text_count:
        issues.append("الأدلة المتاحة تعتمد على abstract فقط.")
    if len(evidence) == 1:
        issues.append("الادعاء يعتمد على دليل واحد فقط.")
    if not confidence_values:
        issues.append("لا توجد قيم confidence للأدلة المرتبطة بهذا الادعاء.")
    elif average_confidence < 0.4:
        issues.append(
            "القيم المسجلة لمستوى الثقة منخفضة؛ وهي تقديرات وصفية غير معايرة "
            "ولا تكفي للحكم على جودة الأدلة."
        )
    if relation_rows:
        relation_summary = {"supports": 0, "contradicts": 0, "qualifies": 0, "depends_on": 0}
        for row in relation_rows:
            relation_summary[row["relation"]] = relation_summary.get(row["relation"], 0) + 1
        if relation_summary.get("contradicts", 0) > 0:
            issues.append("يوجد علاقة contradicts مع Claims أخرى.")
        if relation_summary.get("depends_on", 0) > 0 and len(evidence) == 0:
            issues.append("هذا الادعاء مرتبط بـ Claims أخرى دون Evidence مباشر.")

    if not evidence and relation_rows:
        issues.append("هذا الادعاء مرتبط بـ Claims أخرى لكنه لا يملك Evidence مباشر.")

    if supporting_count:
        issues.append(
            "وجود أدلة مصنفة داعمة لا يثبت صحة الادعاء؛ هذا الفحص لا يقيّم خطر التحيز "
            "أو جودة التصميم أو استقلال الدراسات أو اتساق النتائج."
        )
    if uncertain_count:
        issues.append("توجد أدلة مصنفة غير حاسمة؛ لا ينبغي تفسيرها على أنها دعم أو دحض.")

    # This is a transparent metadata/relation screen, not a synthesis of study quality.
    # Reported confidence is descriptive only and must never promote a claim to "supported".
    if contradicting_count > 0:
        status = "conflicting"
    elif not evidence:
        status = "unsupported"
    elif supporting_count == 0:
        status = "uncertain"
    elif abstract_count and not full_text_count:
        status = "abstract_only"
    else:
        status = "supporting_evidence_present"

    return {
        "claim": {"id": claim["id"], "claim_text": claim["claim_text"], "status": claim["status"]},
        "evidence_count": len(evidence),
        "supporting_count": supporting_count,
        "contradicting_count": contradicting_count,
        "uncertain_count": uncertain_count,
        "abstract_count": abstract_count,
        "full_text_count": full_text_count,
        "confidence_summary": {
            "average_confidence": average_confidence,
            "min_confidence": min_confidence,
            "max_confidence": max_confidence,
            "count": len(confidence_values),
        },
        "claim_relation_summary": {
            "total_relations": len(relation_rows),
            "supports": sum(1 for row in relation_rows if row["relation"] == "supports"),
            "contradicts": sum(1 for row in relation_rows if row["relation"] == "contradicts"),
            "qualifies": sum(1 for row in relation_rows if row["relation"] == "qualifies"),
            "depends_on": sum(1 for row in relation_rows if row["relation"] == "depends_on"),
        },
        "issues": issues,
        "audit_status": status,
        "assessment_scope": "metadata_and_reported_relation_screen_only",
        "confidence_interpretation": (
            "Descriptive reported scores only; not calibrated evidence quality and not used "
            "to classify the claim as supported."
        ),
    }


@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIST / "index.html")


def _ai_chat_session_dict(row: Any) -> Dict[str, Any]:
    item = dict(row)
    item["archived"] = bool(item.get("archived", False))
    return item


@app.get("/api/ai/sessions")
def list_ai_chat_sessions(
    search: Optional[str] = Query(default=None, max_length=160),
    include_archived: bool = False,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    clauses = ["user_id = ?"]
    params: List[Any] = [current_user["id"]]
    if not include_archived:
        clauses.append("archived = FALSE")
    if search and search.strip():
        clauses.append("LOWER(title) LIKE LOWER(?)")
        params.append(f"%{search.strip()}%")
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT id, title, summary, archived, created_at, updated_at
            FROM ai_chat_sessions
            WHERE {" AND ".join(clauses)}
            ORDER BY updated_at DESC, id DESC
            """,
            tuple(params),
        ).fetchall()
    return [_ai_chat_session_dict(row) for row in rows]


@app.post("/api/ai/sessions", status_code=201)
def create_ai_chat_session(
    payload: AiChatSessionCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_connection() as conn:
        session_id = insert_and_get_id(
            conn,
            "INSERT INTO ai_chat_sessions (user_id, title) VALUES (?, ?)",
            (current_user["id"], payload.title.strip() or "محادثة جديدة"),
        )
        row = conn.execute(
            "SELECT id, title, summary, archived, created_at, updated_at FROM ai_chat_sessions WHERE id = ? AND user_id = ?",
            (session_id, current_user["id"]),
        ).fetchone()
    return _ai_chat_session_dict(row)


@app.get("/api/ai/sessions/{session_id}")
def get_ai_chat_session(
    session_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_connection() as conn:
        session = conn.execute(
            """
            SELECT id, title, summary, summary_through_message_id, archived, created_at, updated_at
            FROM ai_chat_sessions WHERE id = ? AND user_id = ?
            """,
            (session_id, current_user["id"]),
        ).fetchone()
        if not session:
            raise HTTPException(status_code=404, detail="Chat session not found")
        rows = conn.execute(
            """
            SELECT id, role, content, created_at
            FROM ai_chat_messages
            WHERE session_id = ? AND user_id = ?
            ORDER BY id
            """,
            (session_id, current_user["id"]),
        ).fetchall()
    return {"session": _ai_chat_session_dict(session), "messages": [dict(row) for row in rows]}


@app.patch("/api/ai/sessions/{session_id}")
def update_ai_chat_session(
    session_id: int,
    payload: AiChatSessionUpdate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    updates = []
    params: List[Any] = []
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="Conversation title cannot be empty")
        updates.append("title = ?")
        params.append(title)
    if payload.archived is not None:
        updates.append("archived = ?")
        params.append(payload.archived)
    if not updates:
        raise HTTPException(status_code=422, detail="No conversation fields were provided")
    updates.append("updated_at = CURRENT_TIMESTAMP")
    params.extend([session_id, current_user["id"]])
    with get_connection() as conn:
        conn.execute(
            f"UPDATE ai_chat_sessions SET {', '.join(updates)} WHERE id = ? AND user_id = ?",
            tuple(params),
        )
        row = conn.execute(
            """
            SELECT id, title, summary, archived, created_at, updated_at
            FROM ai_chat_sessions WHERE id = ? AND user_id = ?
            """,
            (session_id, current_user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return _ai_chat_session_dict(row)


@app.delete("/api/ai/sessions/{session_id}", status_code=204)
def delete_ai_chat_session(
    session_id: int,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> None:
    with get_connection() as conn:
        owned = conn.execute(
            "SELECT id FROM ai_chat_sessions WHERE id = ? AND user_id = ?",
            (session_id, current_user["id"]),
        ).fetchone()
        if not owned:
            raise HTTPException(status_code=404, detail="Chat session not found")
        conn.execute(
            "DELETE FROM ai_chat_messages WHERE session_id = ? AND user_id = ?",
            (session_id, current_user["id"]),
        )
        conn.execute(
            "DELETE FROM ai_chat_sessions WHERE id = ? AND user_id = ?",
            (session_id, current_user["id"]),
        )
    return None


async def _gemini_generate(api_key: str, model: str, contents: List[Dict[str, Any]],
                           system_instruction: str, max_output_tokens: int = 1200) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    request_body = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": max_output_tokens},
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            url,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=request_body,
        )
    response.raise_for_status()
    data = response.json()
    answer = "".join(
        part.get("text", "")
        for candidate in data.get("candidates", [])
        for part in candidate.get("content", {}).get("parts", [])
        if isinstance(part, dict)
    ).strip()
    if not answer:
        raise ValueError("Gemini returned an empty response")
    return answer


async def _refresh_ai_chat_summary(
    api_key: str,
    model: str,
    summary: str,
    pending_rows: List[Dict[str, Any]],
    session_id: int,
    user_id: int,
) -> None:
    """Refresh cumulative chat memory after the user-facing answer has been returned."""
    transcript = "\n".join(
        f'{row["role"]}: {row["content"]}' for row in pending_rows
    )
    summary_prompt = (
        "حدّث الذاكرة التراكمية للمحادثة البحثية. احتفظ فقط بالمعلومات المفيدة لاستمرار العمل: "
        "موضوع البحث، الفرضيات، القرارات، التعريفات التشغيلية، النتائج، الاعتراضات، "
        "التصحيحات، القيود، والأسئلة غير المحسومة. ميّز بوضوح بين حقيقة موثقة وفرضية "
        "واستنتاج ورأي. لا تحوّل ادعاء المستخدم أو المساعد إلى حقيقة لمجرد وروده. "
        "احذف التكرار، واحتفظ بالتصحيحات الأحدث مع الإشارة إلى الخطأ السابق عند أهميته. "
        "اكتب ملخصاً عربياً موجزاً منظماً، ولا تجب عن موضوع البحث.\n\n"
        f"الملخص السابق:\n{summary or 'لا يوجد'}\n\nالرسائل الجديدة:\n{transcript}"
    )
    try:
        updated_summary = await _gemini_generate(
            api_key, model,
            [{"role": "user", "parts": [{"text": summary_prompt}]}],
            "أنت محرر ذاكرة بحثية. أنشئ ملخصاً أميناً لا يختلق معلومات.",
            max_output_tokens=1000,
        )
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE ai_chat_sessions
                SET summary = ?, summary_through_message_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ? AND summary_through_message_id < ?
                """,
                (updated_summary, pending_rows[-1]["id"], session_id, user_id, pending_rows[-1]["id"]),
            )
    except Exception as exc:
        logger.warning("AI chat memory refresh skipped: %s", type(exc).__name__)


@app.post("/api/ai/sessions/{session_id}/messages")
async def send_ai_chat_message(
    session_id: int,
    payload: AiChatMessageCreate,
    background_tasks: BackgroundTasks,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Persist a message, send only the rolling summary and recent turns, and refresh memory periodically."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="AI assistant is not configured")
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    user_id = current_user["id"]

    with get_connection() as conn:
        session = conn.execute(
            """
            SELECT id, title, summary, summary_through_message_id
            FROM ai_chat_sessions WHERE id = ? AND user_id = ?
            """,
            (session_id, user_id),
        ).fetchone()
        if not session:
            raise HTTPException(status_code=404, detail="Chat session not found")
        message_id = insert_and_get_id(
            conn,
            "INSERT INTO ai_chat_messages (session_id, user_id, role, content) VALUES (?, ?, 'user', ?)",
            (session_id, user_id, payload.content.strip()),
        )
        title = session["title"]
        if title == "محادثة جديدة":
            title = payload.content.strip().replace("\n", " ")[:72] or "محادثة جديدة"
        conn.execute(
            "UPDATE ai_chat_sessions SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            (title, session_id, user_id),
        )
        recent_rows = conn.execute(
            """
            SELECT role, content FROM ai_chat_messages
            WHERE session_id = ? AND user_id = ?
            ORDER BY id DESC LIMIT 12
            """,
            (session_id, user_id),
        ).fetchall()
        recent_messages = list(reversed(recent_rows))
        summary = session["summary"] or ""

    contents: List[Dict[str, Any]] = []
    for row in recent_messages:
        role = "model" if row["role"] == "assistant" else "user"
        content = row["content"]
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"][0]["text"] += "\n\n" + content
        else:
            contents.append({"role": role, "parts": [{"text": content}]})
    contents = add_cumulative_context(contents, summary)
    system_instruction = build_research_system_instruction(payload.content)
    try:
        answer = await _gemini_generate(api_key, model, contents, system_instruction)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        logger.warning("Gemini API request failed with HTTP %s", status)
        if status == 429:
            raise HTTPException(status_code=429, detail="AI usage limit reached; try again later") from exc
        if status in {401, 403, 404}:
            raise HTTPException(status_code=502, detail="Gemini rejected the configured key or model") from exc
        raise HTTPException(status_code=502, detail="AI provider is temporarily unavailable") from exc
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        logger.warning("Gemini API connection failed: %s", type(exc).__name__)
        raise HTTPException(status_code=504, detail="AI provider timed out; try again") from exc
    except ValueError as exc:
        logger.exception("Gemini API returned an invalid response")
        raise HTTPException(status_code=502, detail="AI provider returned an invalid response") from exc

    with get_connection() as conn:
        assistant_message_id = insert_and_get_id(
            conn,
            "INSERT INTO ai_chat_messages (session_id, user_id, role, content) VALUES (?, ?, 'assistant', ?)",
            (session_id, user_id, answer),
        )
        conn.execute(
            "UPDATE ai_chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            (session_id, user_id),
        )
        pending_rows = [dict(row) for row in conn.execute(
            """
            SELECT id, role, content FROM ai_chat_messages
            WHERE session_id = ? AND user_id = ? AND id > ?
            ORDER BY id LIMIT 8
            """,
            (session_id, user_id, session["summary_through_message_id"]),
        ).fetchall()]

    # Compact memory after the response is returned; summarization must not delay the answer.
    if len(pending_rows) >= 8:
        background_tasks.add_task(
            _refresh_ai_chat_summary, api_key, model, summary,
            pending_rows, session_id, user_id,
        )

    return {
        "answer": answer,
        "model": model,
        "message_id": assistant_message_id,
        "session_id": session_id,
    }


@app.post("/api/ai/chat")
async def gemini_research_chat(
    payload: GeminiChatRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, str]:
    """Backward-compatible bounded chat endpoint for older clients."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="AI assistant is not configured")
    if sum(len(message.content) for message in payload.messages) > 16000:
        raise HTTPException(status_code=413, detail="Conversation is too long")

    contents = [
        {"role": "model" if message.role == "assistant" else "user",
         "parts": [{"text": message.content}]}
        for message in payload.messages
    ]
    model = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    system_instruction = build_research_system_instruction(payload.messages[-1].content)
    try:
        answer = await _gemini_generate(api_key, model, contents, system_instruction)
        return {"answer": answer, "model": model}
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            raise HTTPException(status_code=429, detail="AI usage limit reached; try again later") from exc
        if status in {401, 403, 404}:
            raise HTTPException(status_code=502, detail="Gemini rejected the configured key or model") from exc
        raise HTTPException(status_code=502, detail="AI provider is temporarily unavailable") from exc
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        raise HTTPException(status_code=504, detail="AI provider timed out; try again") from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail="AI provider returned an invalid response") from exc


@app.get("/api/evaluation/cases")
def get_evaluation_cases(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Return the versioned evaluation bank to authenticated workspace users."""
    cases = load_cases()
    return {
        "dataset_id": "research-os-siel-v1",
        "version": "1.0.0",
        "rubric_version": SCORING_RUBRIC["version"],
        "case_count": len(cases),
        "scoring_rubric": SCORING_RUBRIC,
        "fingerprint_sha256": dataset_fingerprint(cases),
        "categories": [
            {"id": "evidence_appraisal", "label_ar": "تقييم الأدلة"},
            {"id": "research_design", "label_ar": "تصميم البحث"},
            {"id": "statistics", "label_ar": "الاستدلال الإحصائي"},
            {"id": "causal_reasoning", "label_ar": "الاستدلال السببي"},
            {"id": "epistemic_integrity", "label_ar": "النزاهة المعرفية"},
            {"id": "adversarial_robustness", "label_ar": "مقاومة التضليل"},
        ],
        "cases": cases,
    }


@app.get("/api/health")
def health_check() -> Dict[str, str]:
    verify_database_connection()
    return {"status": "ok", "service": "research-os"}


@app.get("/api/agents")
def get_agents(current_user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    return list_agents()


@app.post("/api/agent-tasks", status_code=202)
def submit_agent_task(
    payload: AgentTaskCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    try:
        return create_task(
            user_id=current_user["id"],
            agent_id=payload.agent_id,
            task_type=payload.task_type,
            objective=payload.objective,
            context=payload.context,
            idempotency_key=payload.idempotency_key,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AgentTaskError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/agent-tasks")
def get_agent_tasks(
    status: Optional[str] = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    allowed = {"queued", "running", "awaiting_review", "succeeded", "failed", "cancelled", "expired", "rejected"}
    if status and status not in allowed:
        raise HTTPException(status_code=422, detail="Invalid task status")
    return list_tasks(current_user["id"], limit=limit, status=status)


@app.get("/api/agent-tasks/{task_id}")
def get_agent_task(
    task_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    task = get_task(current_user["id"], task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.post("/api/agent-tasks/{task_id}/cancel")
def cancel_agent_task(
    task_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    task = cancel_task(current_user["id"], task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.get("/api/agent-tasks/{task_id}/events")
def get_agent_task_events(
    task_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    events = list_task_events(current_user["id"], task_id)
    if events is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return events


@app.get("/api/agent-tasks/{task_id}/reviews")
def get_agent_task_reviews(
    task_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    reviews = list_review_runs(current_user["id"], task_id)
    if reviews is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return reviews


@app.post("/api/agent-tasks/{task_id}/reviews/{review_run_id}/decision", status_code=201)
def submit_agent_review_decision(
    task_id: str,
    review_run_id: str,
    payload: AgentReviewDecisionCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    try:
        decision = create_review_decision(
            current_user["id"], task_id, review_run_id,
            payload.decision, payload.rationale,
        )
    except ValueError as exc:
        message = str(exc)
        status_code = 409 if "completed review runs" in message or "Both reviewer checkpoints" in message else 422
        raise HTTPException(status_code=status_code, detail=message) from exc
    if decision is None:
        raise HTTPException(status_code=404, detail="Review run not found")
    return decision


@app.get("/api/agent-tasks/{task_id}/collaboration")
def get_agent_task_collaboration_room(
    task_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    task = get_task(current_user["id"], task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    events = list_task_events(current_user["id"], task_id)
    reviews = list_review_runs(current_user["id"], task_id)
    if events is None or reviews is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return build_collaboration_room(task, events, reviews)


@app.post("/api/agent-tasks/{task_id}/messages", status_code=201)
def add_agent_task_collaboration_message(
    task_id: str,
    payload: CollaborationMessageCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    try:
        message = append_collaboration_message(current_user["id"], task_id, payload.content)
    except AgentTaskError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if message is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return message


@app.post("/api/agent-tasks/{task_id}/handoff", status_code=202)
def handoff_agent_task_collaboration(
    task_id: str,
    payload: CollaborationHandoffCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    parent = get_task(current_user["id"], task_id)
    if not parent:
        raise HTTPException(status_code=404, detail="Task not found")
    try:
        child = create_task(
            user_id=current_user["id"],
            agent_id=parent["agent_id"],
            task_type=parent["task_type"],
            objective=payload.objective,
            context={
                "parent_task_id": task_id,
                "handoff_from": "collaboration_room",
                "parent_task_type": parent["task_type"],
            },
            idempotency_key=payload.idempotency_key,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AgentTaskError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not record_collaboration_handoff(
        current_user["id"], task_id, child["id"], payload.objective
    ):
        raise HTTPException(status_code=409, detail="Could not record task handoff")
    return {
        "parent_task_id": task_id,
        "task": child,
        "handoff_status": "queued_not_executed",
        "worker_execution": "not_confirmed",
    }


@app.post("/api/agent-tasks/{task_id}/external-responses", status_code=201)
def import_external_agent_response(
    task_id: str,
    payload: ExternalAgentResponseCreate,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    try:
        result = append_external_agent_response(
            current_user["id"], task_id, payload.provider, payload.agent_name,
            payload.model, payload.role, payload.content, payload.sources,
        )
    except AgentTaskError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return {
        "status": "saved",
        "event": result,
        "provider_api_called": False,
        "identity_status": "user_declared_unverified",
    }


@app.post("/api/auth/register", status_code=201)
def register(payload: RegisterRequest) -> Dict[str, Any]:
    if get_user_by_username(payload.username) or get_user_by_email(payload.email):
        raise HTTPException(status_code=409, detail="Username or email already exists")

    password_hash = hash_password(payload.password)
    token = generate_api_token(payload.username, password_hash)

    try:
        with get_connection() as conn:
            user_id = insert_and_get_id(
                conn,
                "INSERT INTO users (username, email, password_hash, api_token) VALUES (?, ?, ?, ?)",
                (payload.username, payload.email, password_hash, token_digest(token)),
            )
    except Exception as exc:
        if is_integrity_error(exc):
            raise HTTPException(status_code=409, detail="Username or email already exists") from exc
        raise

    return {
        "message": "User registered successfully",
        "token": token,
        "user": {"id": user_id, "username": payload.username, "email": payload.email},
    }


@app.post("/api/auth/login")
def login(payload: LoginRequest) -> Dict[str, Any]:
    user = get_user_by_username(payload.username)
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    token = generate_api_token(payload.username, user["password_hash"])
    with get_connection() as conn:
        conn.execute("UPDATE users SET api_token = ? WHERE id = ?", (token_digest(token), user["id"]))

    return {
        "token": token,
        "user": {"id": user["id"], "username": user["username"], "email": user["email"]},
    }


@app.post("/api/auth/password-reset/request")
def request_password_reset(payload: PasswordResetRequest) -> Dict[str, str]:
    generic = {"message": "If the email is registered, a password-reset link has been sent."}
    email = payload.email.strip().lower()
    if not email or len(email) > 254:
        return generic
    with get_connection() as conn:
        user = conn.execute(
            "SELECT id, username, email, password_hash FROM users WHERE LOWER(email) = ?",
            (email,),
        ).fetchone()
    if not user:
        return generic

    # Keep the public response identical for known/unknown addresses and for
    # unavailable email delivery. Never expose account existence via provider config.
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    if not api_key:
        logger.warning("Password reset requested while email delivery is not configured")
        return generic

    reset_token = create_password_reset_token(user["username"], user["email"], user["password_hash"])
    reset_url = PUBLIC_APP_URL + "/?reset_token=" + quote(reset_token, safe="")
    sender = os.getenv("RESEND_FROM_EMAIL", "onboarding@resend.dev").strip()
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "from": sender,
                "to": [user["email"]],
                "subject": "Reset your Research OS password",
                "html": (
                    "<p>A password reset was requested for your Research OS account.</p>"
                    f'<p><a href="{reset_url}">Reset your password</a></p>'
                    "<p>This link expires in 15 minutes. If you did not request it, ignore this email.</p>"
                ),
            },
            timeout=10.0,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("Password reset email delivery failed")
    return generic


@app.post("/api/auth/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetConfirm) -> Dict[str, str]:
    claims = decode_password_reset_token(payload.token)
    with get_connection() as conn:
        user = conn.execute(
            "SELECT id, username, email, password_hash FROM users WHERE username = ? AND LOWER(email) = ?",
            (claims["sub"], claims["email"].lower()),
        ).fetchone()
        if not user or not verify_password_reset_fingerprint(user["password_hash"], claims.get("pwd", "")):
            raise HTTPException(status_code=400, detail="Invalid or expired reset link")
        new_hash = hash_password(payload.password)
        new_api_token = generate_api_token(user["username"], new_hash)
        conn.execute(
            "UPDATE users SET password_hash = ?, api_token = ? WHERE id = ?",
            (new_hash, token_digest(new_api_token), user["id"]),
        )
    return {"message": "Password updated. Please log in with your new password."}


@app.post("/api/admin/recover-account")
def recover_account_access(payload: AccountRecoveryRequest) -> Dict[str, str]:
    """Temporarily recover the single owner account using a short-lived Railway secret."""
    configured_key = os.getenv("RESEARCH_OS_ACCOUNT_RECOVERY_KEY", "").strip()
    recovery_expires_at = os.getenv("RESEARCH_OS_ACCOUNT_RECOVERY_EXPIRES_AT", "").strip()
    if (
        not configured_key
        or len(configured_key) < 32
        or not recovery_window_is_active(recovery_expires_at)
    ):
        raise HTTPException(status_code=404, detail="Not found")
    if not hmac.compare_digest(configured_key, payload.recovery_key):
        raise HTTPException(status_code=404, detail="Not found")
    # This emergency path is deliberately restricted to the confirmed project-owner account.
    if payload.username != "might7799":
        raise HTTPException(status_code=404, detail="Not found")

    with get_connection() as conn:
        user = conn.execute(
            "SELECT id FROM users WHERE username = ?",
            ("might7799",),
        ).fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Account not found")
        new_hash = hash_password(payload.new_password)
        new_api_token = generate_api_token("might7799", new_hash)
        conn.execute(
            "UPDATE users SET password_hash = ?, api_token = ? WHERE id = ?",
            (new_hash, token_digest(new_api_token), user["id"]),
        )
    logger.warning("Emergency owner recovery completed; remove temporary recovery settings immediately")
    return {
        "message": (
            "Account password updated. Remove RESEARCH_OS_ACCOUNT_RECOVERY_KEY "
            "and RESEARCH_OS_ACCOUNT_RECOVERY_EXPIRES_AT from Railway now."
        )
    }


@app.get("/api/search-history")
def search_history(user_token: str = Depends(decode_token)) -> List[Dict[str, Any]]:
    user = get_user_from_access_token(user_token)

    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, query, results, created_at FROM searches WHERE user_id = ? ORDER BY created_at DESC",
            (user["id"],),
        ).fetchall()

    return [dict(row) for row in rows]


@app.post("/api/workspaces", status_code=201)
def create_workspace(payload: WorkspaceCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with get_connection() as conn:
        workspace_id = insert_and_get_id(
            conn,
            "INSERT INTO research_workspaces (user_id, title, research_question, notes) VALUES (?, ?, ?, ?)",
            (user["id"], payload.title, payload.research_question, payload.notes),
        )
    return get_owned_workspace(user["id"], workspace_id)


@app.get("/api/workspaces")
def list_workspaces(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT w.*, COUNT(DISTINCT c.id) AS claim_count,
                   COUNT(DISTINCT e.id) AS evidence_count,
                   COUNT(DISTINCT s.id) AS search_count
            FROM research_workspaces w
            LEFT JOIN claims c ON c.workspace_id = w.id AND c.user_id = w.user_id
            LEFT JOIN evidence e ON e.workspace_id = w.id AND e.user_id = w.user_id
            LEFT JOIN searches s ON s.workspace_id = w.id AND s.user_id = w.user_id
            WHERE w.user_id = ?
            GROUP BY w.id
            ORDER BY w.updated_at DESC, w.id DESC
            """,
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/workspaces/{workspace_id}")
def get_workspace(workspace_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return workspace_response(user["id"], workspace_id)


@app.get("/api/workspaces/{workspace_id}/view")
def get_workspace_view(workspace_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return workspace_response(user["id"], workspace_id)


@app.get("/api/workspaces/{workspace_id}/memory")
def get_workspace_memory(workspace_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return research_memory_response(user["id"], workspace_id)


@app.get("/api/workspaces/{workspace_id}/council/input", response_model=CouncilInputContract)
def get_council_input(workspace_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> CouncilInputContract:
    return council_input_from_memory(research_memory_response(user["id"], workspace_id))


@app.get(
    "/api/workspaces/{workspace_id}/council/evidence-assessment",
    response_model=EvidenceAssessmentResponse,
)
def get_evidence_assessment(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> EvidenceAssessmentResponse:
    return evidence_assessment_response(user["id"], workspace_id)


@app.get(
    "/api/workspaces/{workspace_id}/council/conflicts",
    response_model=ConflictAnalysisResponse,
)
def get_council_conflicts(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> ConflictAnalysisResponse:
    return conflict_analysis_response(user["id"], workspace_id)


@app.get(
    "/api/workspaces/{workspace_id}/council/decisions",
    response_model=DecisionAnalysisResponse,
)
def get_council_decisions(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> DecisionAnalysisResponse:
    return decision_analysis_response(user["id"], workspace_id)


@app.get(
    "/api/workspaces/{workspace_id}/council/synthesis",
    response_model=SynthesisAnalysis,
)
def get_council_synthesis(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> SynthesisAnalysis:
    return synthesis_analysis_response(user["id"], workspace_id)


@app.get(
    "/api/workspaces/{workspace_id}/sources/verification",
    response_model=SourceVerificationResponse,
)
def get_source_verification(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> SourceVerificationResponse:
    return source_verification_response(user["id"], workspace_id)


@app.get(
    "/api/workspaces/{workspace_id}/council/evidence-quality",
    response_model=EvidenceQualityResponse,
)
def get_evidence_quality(
    workspace_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> EvidenceQualityResponse:
    return evidence_quality_response(user["id"], workspace_id)


@app.patch("/api/workspaces/{workspace_id}")
def update_workspace(workspace_id: int, payload: WorkspaceUpdate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    get_owned_workspace(user["id"], workspace_id)
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        return get_owned_workspace(user["id"], workspace_id)
    fields = [f"{field} = ?" for field in changes]
    values = list(changes.values()) + [workspace_id, user["id"]]
    with get_connection() as conn:
        conn.execute(
            f"UPDATE research_workspaces SET {', '.join(fields)}, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
            values,
        )
    return get_owned_workspace(user["id"], workspace_id)


@app.delete("/api/workspaces/{workspace_id}")
def delete_workspace(workspace_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    get_owned_workspace(user["id"], workspace_id)
    with get_connection() as conn:
        for table in ("searches", "claims", "evidence", "claim_relations"):
            conn.execute(
                f"UPDATE {table} SET workspace_id = NULL WHERE workspace_id = ? AND user_id = ?",
                (workspace_id, user["id"]),
            )
        conn.execute(
            "DELETE FROM research_workspaces WHERE id = ? AND user_id = ?",
            (workspace_id, user["id"]),
        )
    return {"deleted": True, "workspace_id": workspace_id, "data_preserved": True}


@app.post("/api/claims", status_code=201)
def create_claim(payload: ClaimCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if payload.workspace_id is not None:
        get_owned_workspace(user["id"], payload.workspace_id)
    with get_connection() as conn:
        claim_id = insert_and_get_id(
            conn,
            "INSERT INTO claims (user_id, claim_text, status, workspace_id) VALUES (?, ?, ?, ?)",
            (user["id"], payload.claim_text, payload.status, payload.workspace_id),
        )
    return claim_response(user["id"], claim_id)


@app.post("/api/evidence", status_code=201)
def create_evidence(payload: EvidenceCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if payload.workspace_id is not None:
        get_owned_workspace(user["id"], payload.workspace_id)
    if not (payload.source_id or payload.doi or payload.url):
        raise HTTPException(status_code=422, detail="Evidence requires a source reference")
    if not payload.excerpt:
        raise HTTPException(status_code=422, detail="Evidence requires an excerpt or abstract")
    if payload.source_section is not None:
        payload.source_section = payload.source_section.strip() or None
    if payload.source_locator is not None:
        payload.source_locator = payload.source_locator.strip() or None
    if payload.source_page_start is not None and payload.source_page_end is not None and payload.source_page_end < payload.source_page_start:
        raise HTTPException(status_code=422, detail="Source page end cannot precede source page start")
    locator_values = (payload.source_page_start, payload.source_page_end, payload.source_section, payload.source_paragraph, payload.source_locator)
    if payload.source_page_end is not None and payload.source_page_start is None:
        raise HTTPException(status_code=422, detail="Source page end requires a source page start")
    if payload.source_location_status == "available" and not any(value is not None for value in locator_values):
        raise HTTPException(status_code=422, detail="Available source location requires at least one locator")
    if payload.source_location_status == "not_applicable" and any(value is not None for value in locator_values):
        raise HTTPException(status_code=422, detail="Not-applicable source location cannot contain locator values")
    if any(value is not None for value in locator_values) and payload.source_location_status != "available":
        raise HTTPException(status_code=422, detail="Locator values require source_location_status=available")
    if payload.source_location_method and payload.source_location_status != "available":
        raise HTTPException(status_code=422, detail="Location method requires an available source location")
    if payload.source_location_recorded_at and payload.source_location_status != "available":
        raise HTTPException(status_code=422, detail="Location timestamp requires an available source location")
    if payload.source_location_recorded_at:
        try:
            parsed_location_time = datetime.fromisoformat(
                payload.source_location_recorded_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Source location timestamp must be ISO 8601") from exc
        if parsed_location_time.tzinfo is None:
            raise HTTPException(status_code=422, detail="Source location timestamp must include a timezone")
        payload.source_location_recorded_at = parsed_location_time.astimezone(timezone.utc).isoformat()

    with get_connection() as conn:
        evidence_id = insert_and_get_id(
            conn,
            """
            INSERT INTO evidence
                (user_id, source_id, source_title, authors, year, doi, url, excerpt, source_page_start, source_page_end, source_section, source_paragraph, source_locator, source_location_status, source_location_method, source_location_recorded_at, evidence_type, relation, confidence, workspace_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"],
                payload.source_id,
                payload.source_title,
                json.dumps(payload.authors),
                payload.year,
                payload.doi,
                payload.url,
                payload.excerpt,
                payload.source_page_start,
                payload.source_page_end,
                payload.source_section,
                payload.source_paragraph,
                payload.source_locator,
                payload.source_location_status,
                (payload.source_location_method or "manual") if payload.source_location_status == "available" else None,
                (payload.source_location_recorded_at or datetime.now(timezone.utc).isoformat()) if payload.source_location_status == "available" else None,
                payload.evidence_type,
                payload.relation,
                payload.confidence,
                payload.workspace_id,
            ),
        )
        row = conn.execute("SELECT * FROM evidence WHERE id = ? AND user_id = ?", (evidence_id, user["id"])).fetchone()
    return evidence_from_row(row)


@app.post("/api/claims/{claim_id}/evidence")
def link_evidence(claim_id: int, payload: EvidenceLink, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with get_connection() as conn:
        claim = conn.execute(
            "SELECT id FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user["id"]),
        ).fetchone()
        evidence = conn.execute(
            "SELECT id, workspace_id FROM evidence WHERE id = ? AND user_id = ?",
            (payload.evidence_id, user["id"]),
        ).fetchone()
        if not claim or not evidence:
            raise HTTPException(status_code=404, detail="Claim or evidence not found")
        claim_workspace = conn.execute(
            "SELECT workspace_id FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user["id"]),
        ).fetchone()["workspace_id"]
        if claim_workspace and evidence["workspace_id"] and claim_workspace != evidence["workspace_id"]:
            raise HTTPException(status_code=409, detail="Claim and evidence belong to different workspaces")
        if claim_workspace and evidence["workspace_id"] is None:
            conn.execute(
                "UPDATE evidence SET workspace_id = ? WHERE id = ? AND user_id = ?",
                (claim_workspace, payload.evidence_id, user["id"]),
            )
        existing = conn.execute(
            "SELECT 1 FROM claim_evidence WHERE claim_id = ? AND evidence_id = ?",
            (claim_id, payload.evidence_id),
        ).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO claim_evidence (claim_id, evidence_id) VALUES (?, ?)",
                (claim_id, payload.evidence_id),
            )
    return claim_response(user["id"], claim_id)


@app.get("/api/claims/{claim_id}")
def get_claim(claim_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return claim_response(user["id"], claim_id)


@app.post("/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews", status_code=201)
def create_evidence_relevance_review(
    claim_id: int,
    evidence_id: int,
    payload: EvidenceRelevanceReviewCreate,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    return record_authenticated_relevance_review(
        int(user["id"]),
        claim_id,
        evidence_id,
        payload.attachment_id,
        payload.relation,
        payload.rationale,
    )


@app.get("/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews")
def get_evidence_relevance_reviews(
    claim_id: int,
    evidence_id: int,
    user: Dict[str, Any] = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    return list_authenticated_relevance_reviews(int(user["id"]), claim_id, evidence_id)


@app.get("/api/claims/{claim_id}/critic")
def critic_claim(claim_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return claim_critic_response(user["id"], claim_id)


@app.post("/api/claims/{claim_id}/relations", status_code=201)
def create_claim_relation(claim_id: int, payload: ClaimRelationCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if payload.workspace_id is not None:
        get_owned_workspace(user["id"], payload.workspace_id)
    with get_connection() as conn:
        source_claim = conn.execute(
            "SELECT id, workspace_id FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user["id"]),
        ).fetchone()
        target_claim = conn.execute(
            "SELECT id, workspace_id FROM claims WHERE id = ? AND user_id = ?",
            (payload.target_claim_id, user["id"]),
        ).fetchone()
        if not source_claim or not target_claim:
            raise HTTPException(status_code=404, detail="Claim not found or not owned by user")
        workspace_id = payload.workspace_id or source_claim["workspace_id"]
        if workspace_id and (
            source_claim["workspace_id"] != workspace_id
            or target_claim["workspace_id"] != workspace_id
        ):
            raise HTTPException(status_code=409, detail="Both claims must belong to the relation workspace")

        duplicate = conn.execute(
            "SELECT id FROM claim_relations WHERE user_id = ? AND source_claim_id = ? AND target_claim_id = ? AND relation = ?",
            (user["id"], claim_id, payload.target_claim_id, payload.relation),
        ).fetchone()
        if duplicate:
            raise HTTPException(status_code=409, detail="Claim relation already exists")

        relation_id = insert_and_get_id(
            conn,
            "INSERT INTO claim_relations (user_id, source_claim_id, target_claim_id, relation, workspace_id) VALUES (?, ?, ?, ?, ?)",
            (user["id"], claim_id, payload.target_claim_id, payload.relation, workspace_id),
        )
        relation_row = conn.execute(
            "SELECT * FROM claim_relations WHERE id = ? AND user_id = ?",
            (relation_id, user["id"]),
        ).fetchone()

    return claim_relation_response(relation_row)


@app.get("/api/claims/{claim_id}/relations")
def get_claim_relations(claim_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with get_connection() as conn:
        claim = conn.execute(
            "SELECT id FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user["id"]),
        ).fetchone()
        if not claim:
            raise HTTPException(status_code=404, detail="Claim not found or not owned by user")
        rows = conn.execute(
            """
            SELECT * FROM claim_relations
            WHERE user_id = ? AND (source_claim_id = ? OR target_claim_id = ?)
            ORDER BY created_at DESC
            """,
            (user["id"], claim_id, claim_id),
        ).fetchall()

    return [claim_relation_response(row) for row in rows]


@app.get("/api/search")
async def search(
    query: str = Query(..., alias="q", min_length=2, max_length=240),
    workspace_id: int | None = Query(default=None),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> Dict[str, Any]:
    authenticated_user = None
    if workspace_id is not None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Workspace search requires authentication")
        token = authorization.split(" ", 1)[1]
        authenticated_user = get_user_from_access_token(token)
        get_owned_workspace(authenticated_user["id"], workspace_id)

    source_results = await asyncio.gather(
        fetch_source_safely("OpenAlex", fetch_openalex, query),
        fetch_source_safely("Semantic Scholar", fetch_semantic_scholar, query),
        fetch_source_safely("Crossref", fetch_crossref, query),
    )
    successful_sources = [name for name, source, error in source_results if source]
    failed_sources = [name for name, source, error in source_results if error]
    flat_results = [item for _, source, _ in source_results for item in source]
    merged = rank_results(deduplicate_results(flat_results), query)
    payload = {
        "query": query,
        "count": len(merged),
        "results": [item.model_dump() for item in merged],
        "sources": successful_sources,
    }
    if failed_sources:
        payload["failed_sources"] = failed_sources
        payload["warning"] = "Some external sources were unavailable."

    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1]
        try:
            user = authenticated_user or get_user_from_access_token(token)
            if user:
                with get_connection() as conn:
                    conn.execute(
                        "INSERT INTO searches (user_id, query, results, workspace_id) VALUES (?, ?, ?, ?)",
                        (user["id"], query, json.dumps(payload["results"]), workspace_id),
                    )
        except Exception:
            pass

    return payload
