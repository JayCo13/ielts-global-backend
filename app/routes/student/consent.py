"""Consent records (2026-12-11, Law 91/2025/QH15 + Decree 356/2025/ND-CP).

The register form and the Google sign-in pop-up both make the user tick (never pre-ticked)
"I have read and agree to the Terms of Use and the Personal Data Protection Policy ... and
confirm I am at least 16 (or have parental consent)". Right after the account exists the
app calls POST /student/consent so the controller can later prove when, how and to which
policy version the user agreed. Auth / registration logic is not touched.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import User, UserConsent
from app.routes.admin.auth import get_current_student
from app.utils.datetime_utils import get_vietnam_time

router = APIRouter()

METHODS = ("register", "google", "update")


class ConsentIn(BaseModel):
    policy_version: str
    method: str = "register"
    age_confirmed: bool = False


def _client_ip(request: Request) -> Optional[str]:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return request.client.host[:64] if request.client else None


@router.post("/consent")
async def record_consent(payload: ConsentIn, request: Request, db: Session = Depends(get_db),
                         current: User = Depends(get_current_student)):
    version = (payload.policy_version or "").strip()[:20]
    if not version:
        raise HTTPException(status_code=400, detail="policy_version is required")
    method = payload.method if payload.method in METHODS else "register"
    db.add(UserConsent(
        user_id=current.user_id,
        policy_version=version,
        method=method,
        age_confirmed=bool(payload.age_confirmed),
        ip_address=_client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:255],
        consented_at=get_vietnam_time().replace(tzinfo=None),
    ))
    db.commit()
    return {"ok": True}


@router.get("/consent")
async def latest_consent(db: Session = Depends(get_db), current: User = Depends(get_current_student)):
    row = (db.query(UserConsent).filter(UserConsent.user_id == current.user_id)
           .order_by(UserConsent.consented_at.desc()).first())
    if not row:
        return {"consented": False}
    return {"consented": True, "policy_version": row.policy_version,
            "consented_at": row.consented_at.isoformat() if row.consented_at else None}
