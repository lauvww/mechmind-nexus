"""学期（AcademicTerm）服务。"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.time import iso_utc
from app.models import TERM_STATUSES, AcademicTerm, utcnow


def term_payload(term: AcademicTerm) -> dict:
    return {
        "id": term.id,
        "academic_year": term.academic_year,
        "term_name": term.term_name,
        "start_date": term.start_date.isoformat() if term.start_date else None,
        "end_date": term.end_date.isoformat() if term.end_date else None,
        "status": term.status,
        "created_at": iso_utc(term.created_at),
    }


def get_term_or_404(session: Session, term_id: int) -> AcademicTerm:
    term = session.get(AcademicTerm, term_id)
    if term is None:
        raise HTTPException(status_code=404, detail="学期不存在")
    return term


def list_terms(session: Session, status: Optional[str] = None) -> list[AcademicTerm]:
    statement = select(AcademicTerm)
    if status:
        statement = statement.where(AcademicTerm.status == status)
    return list(
        session.exec(
            statement.order_by(AcademicTerm.id.desc())  # type: ignore[attr-defined]
        ).all()
    )


def create_term(
    session: Session,
    *,
    academic_year: str,
    term_name: str,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    status: str = "active",
) -> AcademicTerm:
    academic_year = (academic_year or "").strip()
    term_name = (term_name or "").strip()
    if not academic_year or not term_name:
        raise HTTPException(status_code=422, detail="学年和学期名称不能为空")
    if status not in TERM_STATUSES:
        raise HTTPException(status_code=422, detail=f"学期状态必须是 {'/'.join(TERM_STATUSES)}")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    term = AcademicTerm(
        academic_year=academic_year,
        term_name=term_name,
        start_date=start_date,
        end_date=end_date,
        status=status,
    )
    session.add(term)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="该学年学期已存在") from None
    session.refresh(term)
    return term


def update_term(session: Session, term: AcademicTerm, data: dict) -> AcademicTerm:
    if "status" in data and data["status"] not in TERM_STATUSES:
        raise HTTPException(status_code=422, detail=f"学期状态必须是 {'/'.join(TERM_STATUSES)}")
    start_date = data.get("start_date", term.start_date)
    end_date = data.get("end_date", term.end_date)
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="结束日期不能早于开始日期")
    for field in ("academic_year", "term_name", "start_date", "end_date", "status"):
        if field in data:
            value = data[field]
            if field in ("academic_year", "term_name"):
                if not isinstance(value, str) or not value.strip():
                    raise HTTPException(status_code=422, detail="学年和学期名称不能为空")
                value = value.strip()
            setattr(term, field, value)
    session.add(term)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="该学年学期已存在") from None
    session.refresh(term)
    return term


def current_term(session: Session) -> Optional[AcademicTerm]:
    """当前学期：优先取 active，没有则取最新一条。"""
    term = session.exec(
        select(AcademicTerm)
        .where(AcademicTerm.status == "active")
        .order_by(AcademicTerm.id.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    if term is not None:
        return term
    return session.exec(
        select(AcademicTerm).order_by(AcademicTerm.id.desc()).limit(1)  # type: ignore[attr-defined]
    ).first()


__all__ = [
    "create_term",
    "current_term",
    "get_term_or_404",
    "list_terms",
    "term_payload",
    "update_term",
]
