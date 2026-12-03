"""Ai được dùng Live Action (file "speaking" 29/11, "QUY ĐỊNH SỬ DỤNG LIVE ACTION").

  1. Forecast Topics – Luyện TỪNG CÂU HỎI: tài khoản thường được dùng thử đúng MỘT lần trên
     toàn bộ tài khoản; dùng rồi thì khoá, chỉ VIP Speaking mới dùng tiếp.
  2. Forecast Topics – Luyện CẢ CHỦ ĐỀ: chỉ VIP, không có lượt thử.
  3. Mock Test Practice (màn Thi thử): Part 1 dùng CHUNG lượt thử đó (feedback 03/12);
     Part 2, Part 3, Full Test chỉ VIP.

"VIP" ở đây = VIP Speaking (`speaking_test.is_vip`) — gói Listening & Reading không mở.

Lượt dùng thử được ghi VĨNH VIỄN vào `speaking_daily_usage` với feature='live_trial'
(một dòng/tài khoản, `used` = attempt_id của lần thử) — không cần bảng/migration mới. Lượt
thử tính theo cả bài luyện một câu đó, nên câu nhận xét đầu tiên "giữ chỗ" và các lần gọi
lại trong CÙNG bài (thử lại, mạng rớt) vẫn qua; bài sau thì bị chặn.
"""
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.models import SpeakingAttempt, SpeakingDailyUsage, User
from app.utils.datetime_utils import get_vietnam_time

TRIAL_FEATURE = 'live_trial'

VIP_ONLY_MSG = "Live Action is available to Speaking VIP accounts only."
TRIAL_USED_MSG = ("You have used your free Live Action trial. "
                  "Upgrade to Speaking VIP to keep practising with the examiner.")


def _is_vip(db: Session, user: User) -> bool:
    from app.routes.student.speaking_test import is_vip     # tránh import vòng
    return is_vip(user, db)


def trial_attempt_id(db: Session, user_id: int):
    row = db.query(SpeakingDailyUsage.used).filter(
        SpeakingDailyUsage.user_id == user_id,
        SpeakingDailyUsage.feature == TRIAL_FEATURE).first()
    return row[0] if row else None


def status(db: Session, user: User) -> dict:
    """Cho màn chọn chế độ: khoá sẵn thay vì để bấm vào rồi mới báo lỗi."""
    vip = _is_vip(db, user)
    return {
        'live_vip': vip,
        'live_trial_used': (not vip) and trial_attempt_id(db, user.user_id) is not None,
    }


def is_single_question(attempt: SpeakingAttempt) -> bool:
    plan = attempt.plan or {}
    return bool(plan.get('single_question_id'))


def trial_eligible(attempt: SpeakingAttempt) -> bool:
    """Where a free account may spend its one trial: a single Forecast question, or a
    Part 1 mock test (not a whole Forecast Part 1 topic — that stays VIP only)."""
    plan = attempt.plan or {}
    if plan.get('single_question_id'):
        return True
    return attempt.test_type == 'part1' and not plan.get('forecast_topic_id')


def require_live(db: Session, user: User, attempt: SpeakingAttempt) -> None:
    """403 nếu tài khoản này không được Live Action trong bài thi này. Tự giữ lượt thử."""
    if _is_vip(db, user):
        return
    if not trial_eligible(attempt):
        raise HTTPException(status_code=403, detail=VIP_ONLY_MSG)
    used = trial_attempt_id(db, user.user_id)
    if used == attempt.attempt_id:
        return
    if used is not None:
        raise HTTPException(status_code=403, detail=TRIAL_USED_MSG)
    db.add(SpeakingDailyUsage(user_id=user.user_id, day=get_vietnam_time().date(),
                              feature=TRIAL_FEATURE, used=attempt.attempt_id))
    uid, aid = user.user_id, attempt.attempt_id
    try:
        db.commit()
    except IntegrityError:
        # Hai câu gửi cùng lúc: chỉ một dòng được ghi — đọc lại xem có phải bài này không.
        db.rollback()
        if trial_attempt_id(db, uid) != aid:
            raise HTTPException(status_code=403, detail=TRIAL_USED_MSG)
    finally:
        # commit/rollback làm hết hạn mọi đối tượng trong phiên; route đóng DB ngay sau đó
        # rồi mới đọc current_student.user_id → DetachedInstanceError → 500 ("Failed to
        # fetch" ở phòng thi, 30/11). Nạp lại ngay khi phiên còn mở.
        db.refresh(user)
        db.refresh(attempt)
