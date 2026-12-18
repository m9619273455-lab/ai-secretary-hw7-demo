"""Persistent admission and accounting for the public demonstration."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Integer, String, select, text,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, mapped_column

from .ai import AIProcessingError
from .database import Base
from .models import utcnow

TRANSCRIBE = "transcribe"
DETECT = "detect"
SUMMARY = "summary"
TEXT_LIMITS = {DETECT: (3000, 256), SUMMARY: (9000, 2048)}
# Keep integer microdollars and reserve the 30-minute cache-write rate for all input.
STAGE_MAX = {TRANSCRIBE: 22500, DETECT: 5030, SUMMARY: 21490}
UNIT_MAX = 50_000
VIDEO_PLAN = (TRANSCRIBE, DETECT, SUMMARY)
BUDGET_ERROR = "Лимит демонстрационных обработок исчерпан"
CONTROL_ERROR = "AI-обработка временно недоступна"
INPUT_ERROR = "Материал превышает лимит демонстрации. Сократите текст или контекст и попробуйте снова"
active_operation: ContextVar[str | None] = ContextVar("demo_operation", default=None)


class DemoDenied(AIProcessingError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class DemoQuota(Base):
    __tablename__ = "hw7_demo_quota"
    __table_args__ = (
        CheckConstraint("id = 1 AND units_used >= 0 AND units_held >= 0 AND spent >= 0 AND held >= 0"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean)
    unit_limit: Mapped[int] = mapped_column(Integer)
    money_limit: Mapped[int] = mapped_column(BigInteger)
    units_used: Mapped[int] = mapped_column(Integer)
    units_held: Mapped[int] = mapped_column(Integer)
    spent: Mapped[int] = mapped_column(BigInteger)
    held: Mapped[int] = mapped_column(BigInteger)


class DemoOperation(Base):
    __tablename__ = "hw7_demo_operations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    plan: Mapped[str] = mapped_column(String(64))
    started: Mapped[bool] = mapped_column(Boolean, default=False)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True))


class DemoAttempt(Base):
    __tablename__ = "hw7_demo_attempts"

    operation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), primary_key=True)
    state: Mapped[str] = mapped_column(String(16))
    maximum: Mapped[int] = mapped_column(Integer)
    actual: Mapped[int | None] = mapped_column(Integer)
    request_id: Mapped[str | None] = mapped_column(String(100))


class DemoAudit(Base):
    __tablename__ = "hw7_demo_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recorded_at: Mapped[object] = mapped_column(DateTime(timezone=True), default=utcnow)
    change: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(240))


class DemoTraffic(Base):
    __tablename__ = "hw7_demo_traffic"

    scope: Mapped[str] = mapped_column(String(100), primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), index=True)


class DemoUploadGrant(Base):
    __tablename__ = "hw7_demo_upload_grants"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), index=True)
    publish_after: Mapped[object | None] = mapped_column(DateTime(timezone=True), nullable=True)


TABLES = (DemoQuota.__table__, DemoOperation.__table__, DemoAttempt.__table__,
          DemoAudit.__table__, DemoTraffic.__table__, DemoUploadGrant.__table__)


class DemoBudget:
    def __init__(self, session_factory):
        self.sessions = session_factory

    @contextmanager
    def control(self):
        try:
            with self.sessions() as db:
                if db.get_bind().dialect.name == "sqlite":
                    db.execute(text("BEGIN IMMEDIATE"))
                quota = db.scalar(select(DemoQuota).where(DemoQuota.id == 1).with_for_update())
                if quota is None:
                    raise DemoDenied(CONTROL_ERROR, 503)
                yield db, quota
                db.commit()
        except SQLAlchemyError:
            raise DemoDenied(CONTROL_ERROR, 503) from None

    def snapshot(self):
        with self.control() as (db, quota):
            return {
                "enabled": quota.enabled, "limit": quota.unit_limit, "used": quota.units_used,
                "reserved_units": quota.units_held, "remaining": max(0, quota.unit_limit - quota.units_used - quota.units_held),
                "money_limit": quota.money_limit, "spent": quota.spent, "reserved": quota.held,
                "unknown": len(list(db.scalars(select(DemoAttempt).where(DemoAttempt.state == "started")))),
            }

    @staticmethod
    def _require(quota, total):
        if not quota.enabled:
            raise DemoDenied(CONTROL_ERROR, 503)
        if (quota.units_used + quota.units_held >= quota.unit_limit
                or quota.spent + quota.held + total > quota.money_limit):
            raise DemoDenied(BUDGET_ERROR, 429)

    def check(self, stages):
        total = plan_total(stages)
        with self.control() as (_, quota):
            self._require(quota, total)

    def reserve(self, operation_id, stages):
        total = plan_total(stages)
        plan = ",".join(stages)
        with self.control() as (db, quota):
            operation = db.get(DemoOperation, operation_id)
            if operation:
                if operation.closed or operation.plan != plan:
                    raise DemoDenied("Эта попытка обработки уже завершена", 409)
                return
            self._require(quota, total)
            quota.units_held += 1
            quota.held += total
            db.add(DemoOperation(id=operation_id, plan=plan, expires_at=utcnow() + timedelta(hours=2)))
            for stage in stages:
                db.add(DemoAttempt(operation_id=operation_id, stage=stage, state="pending",
                                   maximum=STAGE_MAX[stage]))

    def start(self, stage):
        operation_id = active_operation.get()
        if not operation_id:
            raise DemoDenied(CONTROL_ERROR, 503)
        with self.control() as (db, quota):
            operation = db.get(DemoOperation, operation_id)
            attempt = db.get(DemoAttempt, (operation_id, stage))
            if not quota.enabled:
                raise DemoDenied(CONTROL_ERROR, 503)
            if (not operation or operation.closed or not attempt or attempt.state != "pending"
                    or stage not in operation.plan.split(",")):
                raise DemoDenied("Запрос уже выполнялся. Автоматический повтор отключён", 409)
            previous = operation.plan.split(",")
            for earlier in previous[:previous.index(stage)]:
                earlier_state = db.get(DemoAttempt, (operation_id, earlier)).state
                if earlier_state != "settled" and not (earlier == DETECT and earlier_state == "pending"):
                    raise DemoDenied(CONTROL_ERROR, 503)
            if quota.held < attempt.maximum or quota.spent + quota.held > quota.money_limit:
                raise DemoDenied(BUDGET_ERROR, 429)
            if not operation.started:
                operation.started = True
                quota.units_held -= 1
                quota.units_used += 1
            attempt.state = "started"

    def settle(self, stage, actual, request_id=None):
        operation_id = active_operation.get()
        invalid_cost = False
        with self.control() as (db, quota):
            attempt = db.get(DemoAttempt, (operation_id, stage)) if operation_id else None
            if not attempt or attempt.state != "started":
                raise DemoDenied(CONTROL_ERROR, 503)
            attempt.request_id = request_id[:100] if isinstance(request_id, str) else None
            if actual is None:
                return  # Keep the full hold until the charge can be reconciled.
            if type(actual) is not int or not 0 <= actual <= attempt.maximum:
                quota.enabled = False
                invalid_cost = True
            else:
                self._settle(quota, attempt, actual)
        if invalid_cost:
            raise DemoDenied(CONTROL_ERROR, 503)

    @staticmethod
    def _settle(quota, attempt, actual):
        quota.held -= attempt.maximum
        quota.spent += actual
        attempt.actual = actual
        attempt.state = "settled"

    @staticmethod
    def _close(db, quota, operation):
        if operation.closed:
            return
        operation.closed = True
        if not operation.started:
            quota.units_held -= 1
        for stage in operation.plan.split(","):
            attempt = db.get(DemoAttempt, (operation.id, stage))
            if attempt.state == "pending":
                quota.held -= attempt.maximum
                attempt.state = "released"

    def close(self, operation_id):
        with self.control() as (db, quota):
            operation = db.get(DemoOperation, operation_id)
            if operation:
                self._close(db, quota, operation)

    def expire(self):
        with self.control() as (db, quota):
            for operation in db.scalars(select(DemoOperation).where(
                DemoOperation.closed.is_(False), DemoOperation.expires_at <= utcnow()
            )):
                self._close(db, quota, operation)

    def admin(self, action, reason, *, units=None, money=None, operation=None, stage=None, actual=None):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 240:
            raise ValueError("Укажите основание изменения (до 240 символов)")
        with self.control() as (db, quota):
            if action in {"pause", "resume"}:
                change = f"{action}: {quota.enabled}"
                quota.enabled = action == "resume"
            elif action == "set":
                if (units is None or money is None or units < max(1, quota.units_used + quota.units_held)
                        or money < max(1, quota.spent + quota.held)):
                    raise ValueError("Лимиты должны покрывать расходы и действующие резервы")
                change = f"limits {quota.unit_limit}/{quota.money_limit}->{units}/{money}"
                quota.unit_limit, quota.money_limit = units, money
            elif action == "reconcile":
                attempt = db.get(DemoAttempt, (operation, stage))
                if not attempt or attempt.state != "started" or type(actual) is not int or actual < 0:
                    raise ValueError("Нет незакрытой попытки с указанным идентификатором")
                self._settle(quota, attempt, actual)
                if actual > attempt.maximum or quota.spent + quota.held > quota.money_limit:
                    quota.enabled = False
                change = f"{stage} {operation} {actual}"
            else:
                raise ValueError("Неизвестная команда")
            db.add(DemoAudit(change=change, reason=reason.strip()))

    def traffic(self, scope, amount, maximum, period):
        try:
            with self.sessions.begin() as db:
                self.record_traffic(db, scope, amount, maximum, period)
        except SQLAlchemyError:
            raise DemoDenied(CONTROL_ERROR, 503) from None

    @staticmethod
    def record_traffic(db, scope, amount, maximum, period):
        now = utcnow()
        bucket = int(now.timestamp()) // period
        key = f"{bucket}:{scope}"
        if not 0 < amount <= maximum:
            raise DemoDenied("Слишком много запросов. Попробуйте позже", 429)
        dialect_insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        command = dialect_insert(DemoTraffic).values(
            scope=key, count=amount, expires_at=now + timedelta(seconds=period),
        ).on_conflict_do_update(
            index_elements=[DemoTraffic.scope], set_={"count": DemoTraffic.count + amount},
            where=DemoTraffic.count + amount <= maximum,
        ).returning(DemoTraffic.count)
        if db.scalar(command) is None:
            raise DemoDenied("Слишком много запросов. Попробуйте позже", 429)


def plan_total(stages):
    if not stages or len(set(stages)) != len(stages) or any(stage not in STAGE_MAX for stage in stages):
        raise DemoDenied(CONTROL_ERROR, 503)
    maximum = sum(STAGE_MAX[stage] for stage in stages)
    if maximum > UNIT_MAX:
        raise DemoDenied("Эта обработка не укладывается в лимит демонстрации")
    return maximum
