"""Database-backed Class 104 reminder content and scheduling.

All reminder content, dates and delivery settings live in PostgreSQL. The
worker only queues a due campaign; process_outbox_once owns Telegram delivery.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from html import escape
from uuid import uuid4
from zoneinfo import ZoneInfo

import jdatetime
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from classmate.core.enums import OutboxStatus
from classmate.db.models import (
    AcademicYear,
    ClassGroup,
    ClassMembership,
    ClassReminderCampaign,
    ClassReminderEvent,
    ClassReminderSettings,
    School,
    TelegramOutbox,
    User,
)

EVENT_LABELS = {
    "lesson": "📚 تدریس",
    "exam": "📝 امتحان",
    "homework": "✏️ تکلیف",
    "notice": "📣 اطلاعیه",
    "other": "📌 سایر موارد",
}
WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]
DEFAULT_INTERVAL_HOURS = 8
DEFAULT_MESSAGE_TEMPLATE = "⌯ یادآوری برنامهٔ {class_name}\\n\\n◈ برنامهٔ پیش‌رو\\n\\n{events}\\n\\nᯓ ClassMate"
BATCH_SIZE = 200


def normalize_digits(value: str) -> str:
    return value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def parse_jalali_date(value: str) -> date:
    """Parse a strict Jalali date (YYYY/MM/DD) into a Gregorian database date."""
    clean = normalize_digits(value.strip()).replace("-", "/")
    parts = clean.split("/")
    if len(parts) != 3:
        raise ValueError("تاریخ را به شکل ۱۴۰۵/۰۹/۱۱ وارد کنید.")
    try:
        year, month, day = (int(part) for part in parts)
        return jdatetime.date(year, month, day).togregorian()
    except (TypeError, ValueError) as exc:
        raise ValueError("تاریخ شمسی معتبر نیست؛ سال، ماه و روز را بررسی کنید.") from exc


def format_jalali_date(value: date) -> str:
    jalali = jdatetime.date.fromgregorian(date=value)
    raw = f"{jalali.year:04d}/{jalali.month:02d}/{jalali.day:02d}"
    return normalize_digits(raw).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


async def find_class104(session: AsyncSession) -> tuple[ClassGroup, School] | None:
    rows = (
        await session.execute(
            select(ClassGroup, School)
            .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
            .join(School, AcademicYear.school_id == School.id)
            .where(ClassGroup.is_active.is_(True), School.is_active.is_(True))
        )
    ).all()
    matches: list[tuple[ClassGroup, School]] = []
    for class_group, school in rows:
        name = normalize_digits(
            f"{class_group.name} {class_group.grade} {class_group.section or ''}"
        ).lower()
        grade = normalize_digits(str(class_group.grade)).strip().lower()
        section = normalize_digits(str(class_group.section or "")).strip()
        grade_ten = grade == "10" or "دهم" in name or "grade 10" in name
        if grade_ten and (section == "104" or "104" in name):
            matches.append((class_group, school))
    if len(matches) > 1:
        current_ids = set(
            await session.scalars(
                select(ClassGroup.id)
                .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
                .where(AcademicYear.is_current.is_(True))
            )
        )
        current_matches = [item for item in matches if item[0].id in current_ids]
        if len(current_matches) == 1:
            matches = current_matches
    return matches[0] if len(matches) == 1 else None


async def get_or_create_settings(
    session: AsyncSession, class_id: int, *, actor_id: int | None = None
) -> ClassReminderSettings:
    settings = await session.scalar(
        select(ClassReminderSettings).where(ClassReminderSettings.class_id == class_id)
    )
    if settings is not None:
        return settings
    now = datetime.now(timezone.utc)
    settings = ClassReminderSettings(
        class_id=class_id,
        enabled=False,
        interval_hours=DEFAULT_INTERVAL_HOURS,
        message_template=DEFAULT_MESSAGE_TEMPLATE,
        send_to_group=True,
        send_to_private=True,
        next_send_at=now + timedelta(hours=DEFAULT_INTERVAL_HOURS),
        last_enqueued_at=None,
        updated_by=actor_id,
    )
    session.add(settings)
    await session.flush()
    return settings


async def list_events(
    session: AsyncSession, class_id: int, *, active_only: bool = True
) -> list[ClassReminderEvent]:
    stmt = select(ClassReminderEvent).where(ClassReminderEvent.class_id == class_id)
    if active_only:
        stmt = stmt.where(ClassReminderEvent.is_active.is_(True))
    return list(
        (
            await session.scalars(
                stmt.order_by(ClassReminderEvent.event_date, ClassReminderEvent.id)
            )
        ).all()
    )


def render_reminder_body(
    events: list[ClassReminderEvent],
    *,
    today: date,
    message_template: str = DEFAULT_MESSAGE_TEMPLATE,
    class_name: str = "کلاس دهم ۱۰۴",
) -> str:
    future = [event for event in events if event.is_active and event.event_date > today]
    future.sort(key=lambda event: (event.event_date, event.id))
    if not future:
        return ""
    lines: list[str] = []
    current_day: date | None = None
    for event in future:
        if current_day != event.event_date:
            current_day = event.event_date
            weekday = WEEKDAYS[(current_day.weekday() + 2) % 7]
            if lines:
                lines.append("")
            lines.append(f"{weekday} | {format_jalali_date(current_day)}")
        label = EVENT_LABELS.get(event.event_type, EVENT_LABELS["other"])
        title = escape(event.title)
        lines.append(f"• {label} — {title}")
        if event.details:
            lines.append(f"  ↳ {escape(event.details)}")
    event_text = "\n".join(lines)
    template = escape(message_template)
    return (
        template.replace("{events}", event_text)
        .replace("{class_name}", escape(class_name))
        .replace("{current_date}", format_jalali_date(today))
    )


async def current_reminder_body(
    session: AsyncSession, class_id: int, *, now: datetime | None = None
) -> str:
    context = await session.execute(
        select(ClassGroup, School)
        .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
        .join(School, AcademicYear.school_id == School.id)
        .where(ClassGroup.id == class_id)
    )
    pair = context.one_or_none()
    if pair is None:
        return ""
    class_group, school = pair
    settings = await session.scalar(
        select(ClassReminderSettings).where(ClassReminderSettings.class_id == class_id)
    )
    template = settings.message_template if settings is not None else DEFAULT_MESSAGE_TEMPLATE
    try:
        zone = ZoneInfo(school.timezone or "Asia/Tehran")
    except Exception:
        zone = ZoneInfo("Asia/Tehran")
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    return render_reminder_body(
        await list_events(session, class_id),
        today=today,
        message_template=template,
        class_name=class_group.name,
    )


async def eligible_targets(
    session: AsyncSession,
    class_group: ClassGroup,
    *,
    to_group: bool,
    to_private: bool,
) -> list[dict]:
    targets: list[dict] = []
    if to_group and class_group.group_chat_id is not None:
        targets.append({
            "target_type": "group",
            "target_chat_id": int(class_group.group_chat_id),
            "class_id": class_group.id,
            "recipient_user_id": None,
        })
    if to_private:
        users = (
            await session.scalars(
                select(User)
                .join(ClassMembership, ClassMembership.user_id == User.id)
                .where(
                    ClassMembership.class_id == class_group.id,
                    ClassMembership.is_active.is_(True),
                    User.is_active.is_(True),
                    User.private_chat_started.is_(True),
                )
                .order_by(User.id)
            )
        ).all()
        seen = {target["target_chat_id"] for target in targets}
        for user in users:
            if int(user.telegram_id) in seen:
                continue
            seen.add(int(user.telegram_id))
            targets.append({
                "target_type": "private",
                "target_chat_id": int(user.telegram_id),
                "class_id": class_group.id,
                "recipient_user_id": user.id,
            })
    return targets


async def queue_reminder_campaign(
    session: AsyncSession,
    *,
    class_group: ClassGroup,
    content: str,
    targets: list[dict],
    kind: str,
    actor_id: int | None,
    dedupe_key: str | None = None,
    campaign_id: str | None = None,
) -> tuple[str, int]:
    """Idempotently persist a campaign and its Telegram outbox rows in one transaction."""
    if not content or not targets:
        return "", 0

    campaign_id = campaign_id or uuid4().hex
    campaign_dedupe_key = dedupe_key or f"manual:{class_group.id}:{campaign_id}"
    campaign_values = {
        "id": campaign_id,
        "class_id": class_group.id,
        "kind": kind,
        "dedupe_key": campaign_dedupe_key,
        "content_snapshot": content,
        "recipient_count": len(targets),
        "queued_count": 0,
        "created_by": actor_id,
        "created_at": datetime.now(timezone.utc),
    }

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        campaign_insert = pg_insert(ClassReminderCampaign).values(campaign_values).on_conflict_do_nothing(
            index_elements=[ClassReminderCampaign.dedupe_key]
        ).returning(ClassReminderCampaign.id)
    elif dialect == "sqlite":
        campaign_insert = sqlite_insert(ClassReminderCampaign).values(campaign_values).on_conflict_do_nothing(
            index_elements=[ClassReminderCampaign.dedupe_key]
        ).returning(ClassReminderCampaign.id)
    else:
        raise RuntimeError(f"Unsupported database dialect: {dialect}")

    created_id = (await session.execute(campaign_insert)).scalar_one_or_none()
    if created_id is None:
        existing = await session.scalar(
            select(ClassReminderCampaign).where(
                ClassReminderCampaign.dedupe_key == campaign_dedupe_key
            )
        )
        return (existing.id, 0) if existing is not None else ("", 0)

    campaign_id = created_id
    campaign = await session.get(ClassReminderCampaign, campaign_id)
    if campaign is None:
        raise RuntimeError("Reminder campaign insert was not visible in its transaction")

    now = datetime.now(timezone.utc)
    rows = []
    for target in targets:
        suffix = (
            f"user:{target['recipient_user_id']}"
            if target["target_type"] == "private"
            else f"group:{target['target_chat_id']}"
        )
        rows.append({
            **target,
            "entity_type": None,
            "entity_id": None,
            "expected_record_status": None,
            "text": content,
            "parse_mode": "HTML",
            "disable_notification": False,
            "action_type": None,
            "action_id": None,
            "scheduled_at": now,
            "status": OutboxStatus.PENDING,
            "attempts": 0,
            "last_error": None,
            "locked_at": None,
            "sent_at": None,
            "idempotency_key": f"class-reminder:{campaign_id}:{suffix}",
        })

    inserted = 0
    for offset in range(0, len(rows), BATCH_SIZE):
        chunk = rows[offset:offset + BATCH_SIZE]
        if dialect == "postgresql":
            statement = pg_insert(TelegramOutbox).values(chunk).on_conflict_do_nothing(
                index_elements=[TelegramOutbox.idempotency_key]
            )
        elif dialect == "sqlite":
            statement = sqlite_insert(TelegramOutbox).values(chunk).on_conflict_do_nothing(
                index_elements=[TelegramOutbox.idempotency_key]
            )
        else:
            raise RuntimeError(f"Unsupported database dialect: {dialect}")
        result = await session.execute(statement)
        inserted += max(result.rowcount or 0, 0)
    campaign.queued_count = inserted
    return campaign_id, inserted


async def enqueue_due_class_reminders(
    session: AsyncSession, *, now: datetime | None = None
) -> int:
    """Queue due automated campaigns atomically; process restarts cannot replay a slot."""
    now = now or datetime.now(timezone.utc)
    settings_rows = (
        await session.scalars(
            select(ClassReminderSettings)
            .where(
                ClassReminderSettings.enabled.is_(True),
                ClassReminderSettings.next_send_at <= now,
            )
            .order_by(ClassReminderSettings.next_send_at, ClassReminderSettings.class_id)
            .with_for_update(skip_locked=True)
        )
    ).all()
    queued_total = 0
    for settings in settings_rows:
        class_group = await session.get(ClassGroup, settings.class_id)
        if class_group is None or not class_group.is_active:
            settings.next_send_at = now + timedelta(hours=settings.interval_hours)
            continue
        school = await session.scalar(
            select(School)
            .join(AcademicYear, AcademicYear.school_id == School.id)
            .where(AcademicYear.id == class_group.academic_year_id, School.is_active.is_(True))
        )
        if school is None:
            settings.next_send_at = now + timedelta(hours=settings.interval_hours)
            continue
        try:
            zone = ZoneInfo(school.timezone or "Asia/Tehran")
        except Exception:
            zone = ZoneInfo("Asia/Tehran")
        today = now.astimezone(zone).date()
        content = render_reminder_body(
            await list_events(session, class_group.id),
            today=today,
            message_template=settings.message_template,
            class_name=class_group.name,
        )
        if not content or len(content) > 4096:
            settings.next_send_at = now + timedelta(hours=settings.interval_hours)
            continue
        targets = await eligible_targets(
            session,
            class_group,
            to_group=settings.send_to_group,
            to_private=settings.send_to_private,
        )
        if not targets:
            settings.next_send_at = now + timedelta(hours=settings.interval_hours)
            continue
        slot = settings.next_send_at or now
        if slot.tzinfo is None:
            slot = slot.replace(tzinfo=timezone.utc)
        slot_key = f"automatic:{class_group.id}:{int(slot.timestamp())}"
        try:
            _, queued = await queue_reminder_campaign(
                session,
                class_group=class_group,
                content=content,
                targets=targets,
                kind="automatic",
                actor_id=None,
                dedupe_key=slot_key,
            )
        except Exception:
            # Let the transaction roll back; a later worker pass can retry safely.
            raise
        queued_total += queued
        # The next slot moves only in the same transaction as campaign/outbox creation.
        settings.last_enqueued_at = now
        settings.next_send_at = now + timedelta(hours=settings.interval_hours)
    return queued_total
