"""
CLPMS - request_service.py
Business-rule validation and state transitions for permission requests,
shared by server.py (TCP connection mode) and shared_client.py
(shared-folder connection mode) so both transports enforce identical
rules against the same DatabaseManager. Extracted from server.py's
RequestHandler, which now just wraps these calls with transport-specific
delivery (socket replies / broadcasts).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import config
from database import DatabaseManager
from models import PermissionRequest

logger = logging.getLogger("clpms.request_service")


@dataclass
class ServiceResult:
    ok: bool
    error: Optional[str] = None
    request: Optional[PermissionRequest] = None
    target_role: Optional[str] = None  # only set by create_request


def create_request(db: DatabaseManager, data: dict) -> ServiceResult:
    """Validate and insert a new permission request. On success,
    target_role is which role ("teacher" or "ict") should be notified."""
    try:
        req = PermissionRequest.from_dict(data)
    except Exception:
        logger.exception("Bad new_request payload")
        return ServiceResult(ok=False, error="Invalid request data")

    if req.route not in (config.ROUTE_TEACHER, config.ROUTE_ICT_DIRECT):
        logger.warning("Unknown route %r, defaulting to ICT direct", req.route)
        req.route = config.ROUTE_ICT_DIRECT
    req.status = (config.STATUS_PENDING_TEACHER
                  if req.route == config.ROUTE_TEACHER
                  else config.STATUS_PENDING_ICT)

    req = db.insert_request(req)
    target_role = "teacher" if req.route == config.ROUTE_TEACHER else "ict"
    return ServiceResult(ok=True, request=req, target_role=target_role)


def recommend(db: DatabaseManager, request_uid: str, recommendation: str,
              remarks: str, recommended_by: str) -> ServiceResult:
    """Attach a teacher's non-binding recommendation and forward the
    request on to ICT. recommended_by should already be resolved by the
    caller (message field, falling back to the connected client's own
    name) - this only supplies the final fallback to
    config.FALLBACK_TEACHER_NAME, same order as before extraction."""
    remarks = (remarks or "").strip()
    recommended_by = recommended_by or config.FALLBACK_TEACHER_NAME

    if recommendation not in (config.STATUS_APPROVED, config.STATUS_DENIED):
        return ServiceResult(ok=False, error="Invalid recommendation")
    if recommendation == config.STATUS_DENIED and not remarks:
        return ServiceResult(
            ok=False, error="A reason is required to recommend denial.")

    updated = db.set_recommendation(
        request_uid=request_uid, recommendation=recommendation,
        remarks=remarks, recommended_by=recommended_by,
    )
    if updated is None:
        return ServiceResult(
            ok=False,
            error="Request not found or no longer awaiting teacher review.")
    logger.info("Request %s recommended %s by %s",
                updated.request_uid, recommendation, recommended_by)
    return ServiceResult(ok=True, request=updated)


def decide(db: DatabaseManager, request_uid: str, status: str,
           approved_by: str, remarks: str) -> ServiceResult:
    """Record ICT's final decision. approved_by should already be
    resolved by the caller - this only supplies the final fallback to
    "ICT Department", same order as before extraction."""
    if status not in (config.STATUS_APPROVED, config.STATUS_DENIED):
        return ServiceResult(ok=False, error="Invalid status")

    remarks = (remarks or "").strip()
    if status == config.STATUS_DENIED and not remarks:
        return ServiceResult(
            ok=False, error="A reason is required when denying a request.")

    updated = db.set_decision(
        request_uid=request_uid, status=status,
        approved_by=approved_by or "ICT Department", remarks=remarks,
    )
    if updated is None:
        return ServiceResult(ok=False, error="Request not found")
    return ServiceResult(ok=True, request=updated)
