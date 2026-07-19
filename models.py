"""
CLPMS - models.py
Data model classes shared across server, teacher client and receiver.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from datetime import datetime
from typing import Optional
import uuid

import config


def now_str() -> str:
    """Current timestamp string used everywhere in the system."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_request_uid() -> str:
    """Human-friendly unique request identifier, e.g. REQ-9F3A2B."""
    return "REQ-" + uuid.uuid4().hex[:6].upper()


@dataclass
class PermissionRequest:
    """A single laboratory permission request."""

    student_name: str
    admission_number: str
    student_class: str
    reason: str
    duration: str
    lab: str
    teacher: str
    status: str = config.STATUS_PENDING_ICT
    remarks: str = ""
    date_requested: str = field(default_factory=now_str)
    date_approved: str = ""
    approved_by: str = ""
    request_uid: str = field(default_factory=new_request_uid)
    id: Optional[int] = None

    # Who created it and where it was routed
    origin: str = config.ORIGIN_TEACHER
    route: str = config.ROUTE_ICT_DIRECT

    # Teacher's non-binding recommendation (only set when route == "teacher")
    recommendation: str = ""
    recommendation_remarks: str = ""
    recommended_by: str = ""
    recommendation_date: str = ""

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(data: dict) -> "PermissionRequest":
        return PermissionRequest(
            id=data.get("id"),
            request_uid=data.get("request_uid") or new_request_uid(),
            student_name=data.get("student_name", ""),
            admission_number=data.get("admission_number", ""),
            student_class=data.get("student_class", ""),
            reason=data.get("reason", ""),
            duration=data.get("duration", ""),
            lab=data.get("lab", ""),
            teacher=data.get("teacher", ""),
            status=data.get("status", config.STATUS_PENDING_ICT),
            remarks=data.get("remarks", ""),
            date_requested=data.get("date_requested") or now_str(),
            date_approved=data.get("date_approved", ""),
            approved_by=data.get("approved_by", ""),
            origin=data.get("origin", config.ORIGIN_TEACHER),
            route=data.get("route", config.ROUTE_ICT_DIRECT),
            recommendation=data.get("recommendation", ""),
            recommendation_remarks=data.get("recommendation_remarks", ""),
            recommended_by=data.get("recommended_by", ""),
            recommendation_date=data.get("recommendation_date", ""),
        )

    @staticmethod
    def from_row(row) -> "PermissionRequest":
        """Build from a sqlite3.Row."""
        return PermissionRequest(
            id=row["id"],
            request_uid=row["request_uid"],
            student_name=row["student_name"],
            admission_number=row["admission_number"],
            student_class=row["student_class"],
            reason=row["reason"],
            duration=row["duration"],
            lab=row["lab"],
            teacher=row["teacher"],
            status=row["status"],
            remarks=row["remarks"] or "",
            date_requested=row["date_requested"] or "",
            date_approved=row["date_approved"] or "",
            approved_by=row["approved_by"] or "",
            origin=row["origin"] or config.ORIGIN_TEACHER,
            route=row["route"] or config.ROUTE_ICT_DIRECT,
            recommendation=row["recommendation"] or "",
            recommendation_remarks=row["recommendation_remarks"] or "",
            recommended_by=row["recommended_by"] or "",
            recommendation_date=row["recommendation_date"] or "",
        )
