"""Consent records (2026-12-11, Law 91/2025/QH15 + Decree 356/2025/ND-CP).

The register form and the Google sign-in pop-up both make the user tick (never pre-ticked)
"I have read and agree to the Terms of Use and the Personal Data Protection Policy ... and
confirm I am at least 16 (or have parental consent)". Right after the account exists the
app calls POST /student/consent so the controller can later prove when, how and to which
policy version the user agreed to. Auth / registration logic is not touched.

Promotional email (2026-12-16) is a separate, optional box ("I agree to receive emails
about new products, features, offers ..."). Its state lives on users.marketing_opt_in
and every change is logged here too (method marketing_on / marketing_off). Users can
turn it off at any time in their profile (GET/PUT /student/marketing-consent) or with
the unsubscribe link in each promotional email.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.models import User, UserConsent
from app.routes.admin.auth import get_current_student
from app.utils.datetime_utils import get_vietnam_time
from app.utils.email_suppression import set_marketing_opt_in

router = APIRouter()

METHODS = ("register", "google", "update")
MARKETING_POLICY_VERSION = "2026-12-16"


class ConsentIn(BaseModel):
    policy_version: str
    method: str = "register"
    age_confirmed: bool = False
    marketing_opt_in: Optional[bool] = None  # optional second box at sign-up


class MarketingIn(BaseModel):
    opt_in: bool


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
    if payload.marketing_opt_in:
        _log_marketing(db, current, True, request)
    db.commit()
    return {"ok": True}


def _log_marketing(db: Session, user: User, opt_in: bool, request: Request) -> None:
    set_marketing_opt_in(db, user, opt_in)
    db.add(UserConsent(
        user_id=user.user_id,
        policy_version=MARKETING_POLICY_VERSION,
        method="marketing_on" if opt_in else "marketing_off",
        age_confirmed=False,
        ip_address=_client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:255],
        consented_at=get_vietnam_time().replace(tzinfo=None),
    ))


@router.get("/marketing-consent")
async def get_marketing_consent(current: User = Depends(get_current_student)):
    return {"opt_in": bool(current.marketing_opt_in),
            "updated_at": current.marketing_opt_in_at.isoformat() if current.marketing_opt_in_at else None}


@router.put("/marketing-consent")
async def update_marketing_consent(payload: MarketingIn, request: Request, db: Session = Depends(get_db),
                                   current: User = Depends(get_current_student)):
    if bool(current.marketing_opt_in) != payload.opt_in:
        _log_marketing(db, current, payload.opt_in, request)
        db.commit()
    return {"opt_in": payload.opt_in}


@router.get("/consent")
async def latest_consent(db: Session = Depends(get_db), current: User = Depends(get_current_student)):
    row = (db.query(UserConsent).filter(UserConsent.user_id == current.user_id)
           .order_by(UserConsent.consented_at.desc()).first())
    if not row:
        return {"consented": False}
    return {"consented": True, "policy_version": row.policy_version,
            "consented_at": row.consented_at.isoformat() if row.consented_at else None}
