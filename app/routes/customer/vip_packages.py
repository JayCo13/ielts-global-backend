from fastapi import APIRouter, Depends, HTTPException, status, Request
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.models import VIPPackage, VIPSubscription, User, PackageTransaction
from app.routes.admin.auth import get_current_student
from datetime import datetime, timedelta
from typing import List, Optional
from pydantic import BaseModel
import os
from app.utils.datetime_utils import get_vietnam_time
from app.utils.currency import vnd_to_usd, USD_VND_RATE
from app.utils.vip_access import ALL_SKILLS_COVERS, package_covers
from app.utils.affiliate_discount import discount_for_checkout, apply_pct, DiscountCodeError
import logging
logger = logging.getLogger(__name__)
router = APIRouter()


def _affiliate_pct(db, user, code) -> float:
    """Affiliate discount (%) for this checkout — first VIP order only (2026-11-14)."""
    try:
        return discount_for_checkout(db, user, code)
    except DiscountCodeError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

class PackageResponse(BaseModel):
    package_id: int
    name: str
    duration_months: int
    price: float
    price_usd: float | None = None   # display price; the charge itself is `price` (VND)
    description: str | None
    package_type: str
    skill_type: str | None

@router.get("/packages/available", response_model=List[PackageResponse])
async def get_available_packages(
    db: Session = Depends(get_db)
):
    """Get all available VIP packages (public endpoint)"""
    packages = db.query(VIPPackage).filter(VIPPackage.is_active == True).all()
    
    return [{
        "package_id": pkg.package_id,
        "name": pkg.name,
        "duration_months": pkg.duration_months,
        "price": pkg.price,
        "price_usd": vnd_to_usd(pkg.price),
        "description": pkg.description,
        "package_type": pkg.package_type,
        "skill_type": pkg.skill_type
    } for pkg in packages]

@router.get("/currency", response_model=dict)
async def get_display_currency():
    """Fixed rate used to show VND amounts in USD (public; read by the admin UI)."""
    return {"currency": "USD", "usd_vnd_rate": USD_VND_RATE}


@router.get("/subscription/status", response_model=dict)
async def get_subscription_status(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """Get current user's VIP subscription status - supports multiple skill-specific subscriptions"""
    # Get ALL active subscriptions (not just one)
    active_subscriptions = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id,
        VIPSubscription.end_date >= get_vietnam_time().replace(tzinfo=None),
        VIPSubscription.payment_status == "completed"
    ).order_by(VIPSubscription.end_date.desc()).all()
    
    if active_subscriptions:
        # Build skill access map
        skill_access = {
            "reading": False,
            "writing": False,
            "listening": False,
            "all_skills": False
        }
        
        subscriptions_list = []
        for sub in active_subscriptions:
            package = sub.package
            days_remaining = (sub.end_date - get_vietnam_time().replace(tzinfo=None)).days
            
            # Update skill access based on package type. 'all_skills' is the
            # Listening + Reading bundle: it does not include Writing or Speaking
            # (see app/utils/vip_access.py).
            if package.package_type == "all_skills":
                skill_access["all_skills"] = True
                for _skill in ALL_SKILLS_COVERS:
                    skill_access[_skill] = True
            elif package.package_type == "single_skill" and package.skill_type:
                skill_access[package.skill_type] = True
            
            subscriptions_list.append({
                "subscription_id": sub.subscription_id,
                "package_name": package.name,
                "package_type": package.package_type,
                "skill_type": package.skill_type,
                "start_date": sub.start_date,
                "end_date": sub.end_date,
                "days_remaining": days_remaining,
                "is_auto_renew": sub.is_auto_renew,
                "ls_subscription_id": sub.ls_subscription_id,
                "cancelled_at": sub.cancelled_at,
            })
        
        # Get the subscription with the latest end_date for backward compatibility
        primary_subscription = active_subscriptions[0]
        
        return {
            "is_subscribed": True,
            # Backward compatibility fields (from primary subscription)
            "subscription_id": primary_subscription.subscription_id,
            "package_name": primary_subscription.package.name,
            "package_type": primary_subscription.package.package_type,
            "skill_type": primary_subscription.package.skill_type,
            "start_date": primary_subscription.start_date,
            "end_date": primary_subscription.end_date,
            "days_remaining": (primary_subscription.end_date - get_vietnam_time().replace(tzinfo=None)).days,
            "is_auto_renew": primary_subscription.is_auto_renew,
            "ls_subscription_id": primary_subscription.ls_subscription_id,
            # New fields for multiple subscriptions
            "subscriptions": subscriptions_list,
            "skill_access": skill_access,
            "has_reading_access": skill_access["reading"],
            "has_writing_access": skill_access["writing"],
            "has_listening_access": skill_access["listening"],
            "has_all_skills_access": skill_access["all_skills"]
        }
    
    return {
        "is_subscribed": False,
        "message": "No active VIP subscription",
        "subscriptions": [],
        "skill_access": {
            "reading": False,
            "writing": False,
            "listening": False,
            "all_skills": False
        },
        "has_reading_access": False,
        "has_writing_access": False,
        "has_listening_access": False,
        "has_all_skills_access": False
    }


# ========================
# Lemon Squeezy Endpoints
# ========================

@router.post("/packages/{package_id}/create-checkout", response_model=dict)
async def create_checkout(
    package_id: int,
    code: Optional[str] = None,
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Create a Lemon Squeezy checkout session for a one-time VIP package purchase.
    Returns a checkout URL that the frontend opens as an overlay.

    The LS store sells single payments (no auto-renew): the order_created webhook
    activates VIP for duration_months * 30 days. The charge is overridden to the
    package's USD display price (custom_price), so the variant's own dashboard
    price does not need to match each package.
    """
    from app.utils.lemonsqueezy_service import create_checkout as ls_create_checkout

    package = db.query(VIPPackage).filter(
        VIPPackage.package_id == package_id,
        VIPPackage.is_active == True
    ).first()
    
    if not package:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Package not found or not available"
        )
    
    # Per-package variant, else one shared single-payment variant for every package
    variant_id = package.ls_variant_id or os.getenv("LEMONSQUEEZY_DEFAULT_VARIANT_ID")
    if not variant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This package is not configured for payment yet. Please contact support."
        )

    price_usd = vnd_to_usd(package.price)
    if price_usd <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This package is not configured for payment yet. Please contact support."
        )

    # Affiliate discount on the first VIP order; the webhook checks price_cents below
    discount_pct = _affiliate_pct(db, current_user, code)
    if discount_pct:
        price_usd = round(int(round(apply_pct(price_usd * 100, discount_pct))) / 100.0, 2)
    
    # Rate limiting: max 20 payment requests per user per 5 minutes
    five_min_ago = get_vietnam_time().replace(tzinfo=None) - timedelta(minutes=5)
    recent_count = db.query(PackageTransaction).filter(
        PackageTransaction.user_id == current_user.user_id,
        PackageTransaction.created_at >= five_min_ago,
        PackageTransaction.status != "reject"
    ).count()
    
    if recent_count >= 20:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many payment requests. Please try again later."
        )
    
    # Create Lemon Squeezy checkout
    try:
        frontend_url = os.getenv("FRONTEND_URL", "https://ieltscomputertest.com")
        result = ls_create_checkout(
            variant_id=variant_id,
            custom_data={
                "user_id": str(current_user.user_id),
                "package_id": str(package_id),
                "checkout_type": "one_time",
                "price_cents": str(int(round(price_usd * 100))),
            },
            user_email=current_user.email or "",
            user_name=current_user.username or "",
            custom_price=int(round(price_usd * 100)),
            product_name=package.name,
            product_description=(
                f"{package.duration_months} month{'s' if package.duration_months > 1 else ''} "
                "of VIP access. One-time payment, no automatic renewal."
            ),
            redirect_url=frontend_url + "/payment-processing",
        )
        
        return {
            "message": "Checkout created successfully",
            "checkout_url": result["checkout_url"],
            "checkout_id": result["checkout_id"],
            "package_name": package.name,
            "price": float(package.price),
            "price_usd": price_usd,
            "discount_pct": discount_pct,
        }
    except Exception as e:
        logger.error(f"Lemon Squeezy checkout creation failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create payment checkout. Please try again later."
        )


@router.post("/packages/{package_id}/purchase", response_model=dict)
async def purchase_package(
    package_id: int,
    request: Request,
    code: Optional[str] = None,
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Create a PayOS payment link for a one-time VIP package purchase.
    Returns a hosted checkout URL that the frontend redirects to.
    """
    import time
    from app.utils.payos_service import create_payment_link

    package = db.query(VIPPackage).filter(
        VIPPackage.package_id == package_id,
        VIPPackage.is_active == True
    ).first()

    if not package:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Package not found or not available"
        )

    # Affiliate discount on the first VIP order (VND amount charged by PayOS)
    discount_pct = _affiliate_pct(db, current_user, code)
    charge_vnd = int(round(apply_pct(package.price, discount_pct)))

    # Rate limiting: max 20 payment requests per user per 5 minutes
    five_min_ago = get_vietnam_time().replace(tzinfo=None) - timedelta(minutes=5)
    recent_count = db.query(PackageTransaction).filter(
        PackageTransaction.user_id == current_user.user_id,
        PackageTransaction.created_at >= five_min_ago,
        PackageTransaction.status != "reject"
    ).count()

    if recent_count >= 20:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many payment requests. Please try again later."
        )

    # Cancel existing pending PayOS transactions for same user+package (may have expired on PayOS side)
    existing_pending = db.query(PackageTransaction).filter(
        PackageTransaction.user_id == current_user.user_id,
        PackageTransaction.package_id == package_id,
        PackageTransaction.status == "pending",
        PackageTransaction.payment_method == "payos",
    ).all()

    for old_txn in existing_pending:
        old_txn.status = "reject"
        old_txn.admin_note = "Auto-cancelled: new transaction created"
        if old_txn.subscription_id:
            old_sub = db.query(VIPSubscription).filter(
                VIPSubscription.subscription_id == old_txn.subscription_id
            ).first()
            if old_sub and old_sub.payment_status == "pending":
                old_sub.payment_status = "reject"
    if existing_pending:
        db.commit()

    # Subscription stacking: new access starts when the latest subscription that
    # ALREADY covers the same skill ends. package_covers() keeps that honest: an
    # all_skills (Listening + Reading) subscription must not delay a Writing or
    # Speaking purchase.
    if package.package_type == "single_skill":
        active_subscription = db.query(VIPSubscription).join(VIPPackage).filter(
            VIPSubscription.user_id == current_user.user_id,
            VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
            VIPSubscription.payment_status == "completed",
            package_covers(package.skill_type)
        ).order_by(VIPSubscription.end_date.desc()).first()
    else:
        active_subscription = db.query(VIPSubscription).join(VIPPackage).filter(
            VIPSubscription.user_id == current_user.user_id,
            VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
            VIPSubscription.payment_status == "completed",
            VIPPackage.package_type == "all_skills"
        ).order_by(VIPSubscription.end_date.desc()).first()

    if active_subscription:
        start_date = active_subscription.end_date
    else:
        start_date = get_vietnam_time().replace(tzinfo=None)

    end_date = start_date + timedelta(days=package.duration_months * 30)

    # Create subscription (pending)
    subscription = VIPSubscription(
        user_id=current_user.user_id,
        package_id=package_id,
        start_date=start_date,
        end_date=end_date,
        payment_status="pending",
        created_at=get_vietnam_time().replace(tzinfo=None)
    )
    db.add(subscription)
    db.commit()
    db.refresh(subscription)

    # Generate unique order code for PayOS (must be a unique positive integer)
    order_code = int(f"{int(time.time())}{subscription.subscription_id}")

    # Create transaction record
    transaction = PackageTransaction(
        user_id=current_user.user_id,
        package_id=package_id,
        subscription_id=subscription.subscription_id,
        amount=charge_vnd,
        payment_method="payos",
        status="pending",
        payos_order_code=order_code,
        created_at=get_vietnam_time().replace(tzinfo=None)
    )
    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    # Create PayOS payment link
    try:
        return_url = os.getenv("PAYOS_RETURN_URL", "https://ieltscomputertest.com/payment-processing")
        cancel_url = os.getenv("PAYOS_CANCEL_URL", "https://ieltscomputertest.com/payment-cancel")

        # PayOS description max 25 chars - strip "(...)" suffix
        clean_name = package.name.split("(")[0].strip()
        description = clean_name[:25]

        payos_response = create_payment_link(
            order_code=order_code,
            amount=charge_vnd,
            description=description,
            return_url=return_url,
            cancel_url=cancel_url,
        )

        checkout_url = payos_response.checkout_url

        # Save checkout URL for reference
        transaction.payos_checkout_url = checkout_url
        db.commit()

        return {
            "message": "Payment link created successfully",
            "transaction_id": transaction.transaction_id,
            "checkoutUrl": checkout_url,
            "status": "pending"
        }
    except Exception as e:
        logger.error(f"PayOS payment link creation failed: {e}", exc_info=True)
        # If PayOS fails, clean up the pending records
        db.delete(transaction)
        db.delete(subscription)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create payment link. Please try again later."
        )


@router.post("/packages/{package_id}/ninepay-checkout", response_model=dict)
async def create_ninepay_checkout(
    package_id: int,
    method: str = "CREDIT_CARD",
    code: Optional[str] = None,
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Create a 9Pay payment URL (card, Apple Pay or Google Pay via ?method=) for a one-time VIP package purchase.
    Runs alongside Lemon Squeezy: the card is charged package.price in VND and the
    9Pay IPN (routes/customer/ninepay_webhook.py) activates the VIP.
    """
    import time
    from app.utils import ninepay_service

    if not ninepay_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Card payment via 9Pay is not available right now."
        )

    package = db.query(VIPPackage).filter(
        VIPPackage.package_id == package_id,
        VIPPackage.is_active == True
    ).first()

    if not package:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Package not found or not available"
        )

    method = (method or "CREDIT_CARD").upper()
    if method not in ninepay_service.METHOD_LIMITS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported payment method."
        )

    # Affiliate discount on the first VIP order (VND amount charged by 9Pay)
    discount_pct = _affiliate_pct(db, current_user, code)
    charge_vnd = int(round(apply_pct(package.price, discount_pct)))

    # 9Pay per-transaction VND limits depend on the method
    min_vnd, max_vnd = ninepay_service.METHOD_LIMITS[method]
    if not (min_vnd <= charge_vnd <= max_vnd):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This package cannot be paid with 9Pay."
        )

    # Rate limiting: max 20 payment requests per user per 5 minutes
    five_min_ago = get_vietnam_time().replace(tzinfo=None) - timedelta(minutes=5)
    recent_count = db.query(PackageTransaction).filter(
        PackageTransaction.user_id == current_user.user_id,
        PackageTransaction.created_at >= five_min_ago,
        PackageTransaction.status != "reject"
    ).count()

    if recent_count >= 20:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many payment requests. Please try again later."
        )

    # Cancel existing pending 9Pay transactions for same user+package (abandoned card forms)
    existing_pending = db.query(PackageTransaction).filter(
        PackageTransaction.user_id == current_user.user_id,
        PackageTransaction.package_id == package_id,
        PackageTransaction.status == "pending",
        PackageTransaction.payment_method == "9pay",
    ).all()

    for old_txn in existing_pending:
        old_txn.status = "reject"
        old_txn.admin_note = "Auto-cancelled: new transaction created"
        if old_txn.subscription_id:
            old_sub = db.query(VIPSubscription).filter(
                VIPSubscription.subscription_id == old_txn.subscription_id
            ).first()
            if old_sub and old_sub.payment_status == "pending":
                old_sub.payment_status = "reject"
    if existing_pending:
        db.commit()

    # Subscription stacking, same rule as the PayOS purchase above
    if package.package_type == "single_skill":
        active_subscription = db.query(VIPSubscription).join(VIPPackage).filter(
            VIPSubscription.user_id == current_user.user_id,
            VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
            VIPSubscription.payment_status == "completed",
            package_covers(package.skill_type)
        ).order_by(VIPSubscription.end_date.desc()).first()
    else:
        active_subscription = db.query(VIPSubscription).join(VIPPackage).filter(
            VIPSubscription.user_id == current_user.user_id,
            VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
            VIPSubscription.payment_status == "completed",
            VIPPackage.package_type == "all_skills"
        ).order_by(VIPSubscription.end_date.desc()).first()

    if active_subscription:
        start_date = active_subscription.end_date
    else:
        start_date = get_vietnam_time().replace(tzinfo=None)

    end_date = start_date + timedelta(days=package.duration_months * 30)

    # Create subscription (pending)
    subscription = VIPSubscription(
        user_id=current_user.user_id,
        package_id=package_id,
        start_date=start_date,
        end_date=end_date,
        payment_status="pending",
        created_at=get_vietnam_time().replace(tzinfo=None)
    )
    db.add(subscription)
    db.commit()
    db.refresh(subscription)

    # Unique merchant invoice number (9Pay max 30 chars)
    invoice_no = f"EOC{subscription.subscription_id}T{int(time.time())}"

    # Create transaction record; amount is VND, like PayOS rows
    transaction = PackageTransaction(
        user_id=current_user.user_id,
        package_id=package_id,
        subscription_id=subscription.subscription_id,
        amount=charge_vnd,
        payment_method="9pay",
        status="pending",
        transaction_code=invoice_no,
        created_at=get_vietnam_time().replace(tzinfo=None)
    )
    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    try:
        frontend_url = os.getenv("FRONTEND_URL", "https://ieltscomputertest.com").rstrip("/")
        return_url = os.getenv("NINEPAY_RETURN_URL", f"{frontend_url}/payment-processing")
        return_url = f"{return_url}?provider=9pay&invoice={invoice_no}"
        description = f"ieltscomputertest.com VIP - {package.name}"[:255]

        checkout_url = ninepay_service.create_payment_url(
            invoice_no=invoice_no,
            amount=charge_vnd,
            description=description,
            return_url=return_url,
            back_url=f"{frontend_url}/vip-packages",
            method=method,
        )

        return {
            "message": "Payment link created successfully",
            "transaction_id": transaction.transaction_id,
            "invoice_no": invoice_no,
            "checkoutUrl": checkout_url,
            "amount_vnd": charge_vnd,
            "discount_pct": discount_pct,
            "status": "pending"
        }
    except Exception as e:
        logger.error(f"9Pay payment URL creation failed: {e}", exc_info=True)
        db.delete(transaction)
        db.delete(subscription)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create payment link. Please try again later."
        )


@router.post("/subscription/cancel", response_model=dict)
async def cancel_subscription(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Cancel the user's active Lemon Squeezy subscription.
    VIP stays active until the end of the current billing period.
    """
    from app.utils.lemonsqueezy_service import cancel_subscription as ls_cancel

    # Find active subscription with LS subscription ID
    active_sub = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id,
        VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
        VIPSubscription.payment_status == "completed",
        VIPSubscription.ls_subscription_id.isnot(None),
        VIPSubscription.is_auto_renew == True,
    ).order_by(VIPSubscription.end_date.desc()).first()

    if not active_sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active subscription found to cancel."
        )
    
    try:
        result = ls_cancel(active_sub.ls_subscription_id)
        
        # Update local records
        active_sub.is_auto_renew = False
        active_sub.cancelled_at = get_vietnam_time().replace(tzinfo=None)
        db.commit()
        
        return {
            "message": "Subscription cancelled. Your VIP access will remain active until the end of the current billing period.",
            "ends_at": result.get("ends_at"),
            "subscription_id": active_sub.subscription_id,
        }
    except Exception as e:
        logger.error(f"Failed to cancel LS subscription: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to cancel subscription. Please try again or contact support."
        )


@router.post("/subscription/resume", response_model=dict)
async def resume_subscription(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Resume a cancelled Lemon Squeezy subscription (before it expires).
    Re-enables auto-renewal so the subscription continues.
    """
    from app.utils.lemonsqueezy_service import resume_subscription as ls_resume

    # Find cancelled subscription that hasn't expired yet
    cancelled_sub = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id,
        VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
        VIPSubscription.payment_status == "completed",
        VIPSubscription.ls_subscription_id.isnot(None),
        VIPSubscription.is_auto_renew == False,
        VIPSubscription.cancelled_at.isnot(None),
    ).order_by(VIPSubscription.end_date.desc()).first()

    if not cancelled_sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No cancelled subscription found to resume."
        )

    try:
        result = ls_resume(cancelled_sub.ls_subscription_id)

        # Update local records
        cancelled_sub.is_auto_renew = True
        cancelled_sub.cancelled_at = None
        db.commit()

        return {
            "message": "Subscription resumed! Auto-renewal is now active.",
            "renews_at": result.get("renews_at"),
            "subscription_id": cancelled_sub.subscription_id,
        }
    except Exception as e:
        logger.error(f"Failed to resume LS subscription: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to resume subscription. Please try again or contact support."
        )


@router.get("/subscription/manage", response_model=dict)
async def get_manage_url(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """
    Get Lemon Squeezy Customer Portal URL for billing management.
    The URL is pre-signed and valid for 24 hours.
    """
    from app.utils.lemonsqueezy_service import get_subscription as ls_get_sub

    # Find active subscription with LS subscription ID
    active_sub = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id,
        VIPSubscription.ls_subscription_id.isnot(None),
    ).order_by(VIPSubscription.end_date.desc()).first()

    if not active_sub or not active_sub.ls_subscription_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No subscription found. Please subscribe to a VIP package first."
        )
    
    try:
        result = ls_get_sub(active_sub.ls_subscription_id)
        
        portal_url = result.get("customer_portal_url")
        if not portal_url:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Customer portal URL not available. Please try again later."
            )
        
        return {
            "customer_portal_url": portal_url,
            "update_payment_method_url": result.get("update_payment_method_url"),
            "status": result.get("status"),
            "renews_at": result.get("renews_at"),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get LS manage URL: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get billing management link. Please try again later."
        )


# ========================
# Read-only Endpoints (kept from before)
# ========================

@router.get("/subscription/history", response_model=List[dict])
async def get_subscription_history(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """Get user's VIP subscription history"""
    subscriptions = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id
    ).order_by(VIPSubscription.created_at.desc()).all()
    
    return [{
        "subscription_id": sub.subscription_id,
        "package_name": sub.package.name,
        "start_date": sub.start_date,
        "end_date": sub.end_date,
        "payment_status": sub.payment_status,
        "is_active": sub.end_date > get_vietnam_time().replace(tzinfo=None) and sub.payment_status == "completed",
        "is_auto_renew": sub.is_auto_renew,
        "cancelled_at": sub.cancelled_at,
        "ls_subscription_id": sub.ls_subscription_id,
    } for sub in subscriptions]


@router.get("/transactions/{transaction_id}/status", response_model=dict)
async def get_transaction_status(
    transaction_id: int,
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """Get detailed transaction status"""
    transaction = db.query(PackageTransaction).filter(
        PackageTransaction.transaction_id == transaction_id,
        PackageTransaction.user_id == current_user.user_id
    ).first()
    
    if not transaction:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found"
        )
    
    waiting_time = (get_vietnam_time().replace(tzinfo=None) - transaction.created_at).total_seconds() // 60  # minutes
    
    return {
        "transaction_id": transaction.transaction_id,
        "status": transaction.status,
        "admin_note": transaction.admin_note,
        "created_at": transaction.created_at,
        "package_name": transaction.package.name,
        "amount": float(transaction.amount),
        "payment_method": transaction.payment_method,
        "bank_description": transaction.bank_description,
        "bank_transfer_image": transaction.bank_transfer_image,
        "waiting_time_minutes": waiting_time,
        "subscription_status": transaction.subscription.payment_status if transaction.subscription else None,
        "is_completed": transaction.status == "completed",
        "last_updated": transaction.created_at  # Changed from updated_at to created_at
    }

@router.get("/remaining-days", response_model=dict)
async def get_vip_remaining_days(
    current_user: User = Depends(get_current_student),
    db: Session = Depends(get_db)
):
    """Get the remaining days of the user's VIP subscription"""
    active_subscription = db.query(VIPSubscription).filter(
        VIPSubscription.user_id == current_user.user_id,
        VIPSubscription.end_date > get_vietnam_time().replace(tzinfo=None),
        VIPSubscription.payment_status == "completed"
    ).first()
    
    if not active_subscription:
        return {
            "has_active_subscription": False,
            "remaining_days": 0,
            "message": "No active VIP subscription found"
        }
    
    remaining_days = (active_subscription.end_date - get_vietnam_time().replace(tzinfo=None)).days
    
    return {
        "has_active_subscription": True,
        "remaining_days": remaining_days,
        "end_date": active_subscription.end_date,
        "package_name": active_subscription.package.name,
        "is_auto_renew": active_subscription.is_auto_renew,
    }
