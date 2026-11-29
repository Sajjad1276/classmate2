from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from classmate.core.enums import OutboxStatus
from classmate.db.models import (
    ClassReminderCampaign,
    ClassReminderEvent,
    ClassReminderSettings,
    TelegramOutbox,
)
from classmate.services.owner_reminders import (
    enqueue_due_class_reminders,
    format_jalali_date,
    parse_jalali_date,
    queue_reminder_campaign,
    render_reminder_body,
)


def test_jalali_date_input_round_trips_to_display():
    parsed = parse_jalali_date("۱۴۰۵/۰۹/۱۱")
    assert format_jalali_date(parsed) == "۱۴۰۵/۰۹/۱۱"


def test_invalid_jalali_date_is_rejected():
    with pytest.raises(ValueError):
        parse_jalali_date("۱۴۰۵/۱۳/۴۰")


def test_render_uses_database_events_and_excludes_today_and_past():
    events = [
        ClassReminderEvent(
            id=3, event_type="exam", title="امتحان هندسه",
            details="تا صفحهٔ ۱۶", event_date=date(2026, 12, 2), is_active=True,
        ),
        ClassReminderEvent(
            id=1, event_type="lesson", title="فارسی",
            details="", event_date=date(2026, 11, 28), is_active=True,
        ),
        ClassReminderEvent(
            id=2, event_type="homework", title="انشا",
            details="سه موضوع", event_date=date(2026, 12, 2), is_active=False,
        ),
    ]
    text = render_reminder_body(events, today=date(2026, 11, 29))
    assert "امتحان هندسه" in text
    assert "تا صفحهٔ ۱۶" in text
    assert "فارسی" not in text
    assert "انشا" not in text


@pytest.mark.asyncio
async def test_auto_campaign_is_enqueued_once_and_advances_persisted_slot(world):
    session = world["session"]
    class_group = world["class"]
    class_group.group_chat_id = -1001234567890
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    session.add(ClassReminderSettings(
        class_id=class_group.id,
        enabled=True,
        interval_hours=8,
        send_to_group=True,
        send_to_private=True,
        next_send_at=now - timedelta(minutes=1),
        last_enqueued_at=None,
    ))
    session.add(ClassReminderEvent(
        class_id=class_group.id,
        event_type="exam",
        title="امتحان هندسه",
        details="مرور جزوه",
        event_date=date(2030, 1, 1),
        is_active=True,
        created_by=world["manager"].id,
    ))
    await session.flush()

    queued = await enqueue_due_class_reminders(session, now=now)
    assert queued == 4  # one group plus three active private class members
    await session.flush()

    queued_again = await enqueue_due_class_reminders(
        session, now=now + timedelta(seconds=30)
    )
    assert queued_again == 0
    assert await session.scalar(select(func.count(ClassReminderCampaign.id))) == 1
    assert await session.scalar(select(func.count(TelegramOutbox.id))) == 4

    settings = await session.scalar(
        select(ClassReminderSettings).where(
            ClassReminderSettings.class_id == class_group.id
        )
    )
    assert settings.next_send_at is not None
    next_due = settings.next_send_at
    if next_due.tzinfo is None:
        next_due = next_due.replace(tzinfo=timezone.utc)
    assert next_due > now
    statuses = await session.scalar(
        select(func.count(TelegramOutbox.id)).where(
            TelegramOutbox.status == OutboxStatus.PENDING
        )
    )
    assert statuses == 4


@pytest.mark.asyncio
async def test_manual_campaign_does_not_change_automatic_clock(world):
    session = world["session"]
    class_group = world["class"]
    class_group.group_chat_id = -1001234567890
    due_at = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
    last_at = datetime(2026, 11, 29, 8, 0, tzinfo=timezone.utc)
    settings = ClassReminderSettings(
        class_id=class_group.id,
        enabled=True,
        interval_hours=8,
        send_to_group=True,
        send_to_private=True,
        next_send_at=due_at,
        last_enqueued_at=last_at,
    )
    session.add(settings)
    await session.flush()

    targets = [
        {
            "target_type": "private",
            "target_chat_id": world["student"].telegram_id,
            "class_id": class_group.id,
            "recipient_user_id": world["student"].id,
        }
    ]
    stable_campaign_id = "abc123stablecampaign"
    campaign_id, queued = await queue_reminder_campaign(
        session,
        class_group=class_group,
        content="یادآوری آزمایشی",
        targets=targets,
        kind="manual",
        actor_id=world["manager"].id,
        campaign_id=stable_campaign_id,
        dedupe_key=f"manual:{class_group.id}:{stable_campaign_id}",
    )
    await session.flush()

    assert campaign_id
    assert queued == 1
    assert settings.next_send_at == due_at
    assert settings.last_enqueued_at == last_at

    replay_id, replay_queued = await queue_reminder_campaign(
        session,
        class_group=class_group,
        content="یادآوری آزمایشی",
        targets=targets,
        kind="manual",
        actor_id=world["manager"].id,
        campaign_id=stable_campaign_id,
        dedupe_key=f"manual:{class_group.id}:{stable_campaign_id}",
    )
    assert replay_id == campaign_id
    assert replay_queued == 0
    assert await session.scalar(select(func.count(ClassReminderCampaign.id))) == 1
    assert await session.scalar(select(func.count(TelegramOutbox.id))) == 1


def test_custom_message_template_controls_complete_reminder_text():
    event = ClassReminderEvent(
        id=1,
        event_type="exam",
        title="امتحان ریاضی",
        details="فصل دوم",
        event_date=date(2026, 12, 2),
        is_active=True,
    )
    text = render_reminder_body(
        [event],
        today=date(2026, 11, 29),
        class_name="کلاس دهم ۱۰۴",
        message_template="سلام {class_name} | {current_date}\\n{events}\\nپایان پیام",
    )
    assert text.startswith("سلام کلاس دهم ۱۰۴ | ")
    assert "چهارشنبه | ۱۴۰۵/۰۹/۱۱" in text
    assert "امتحان ریاضی" in text
    assert text.endswith("پایان پیام")
    assert "◈ برنامهٔ پیش‌رو" not in text


@pytest.mark.asyncio
async def test_new_reminder_settings_start_disabled_without_next_send(world):
    from classmate.services.owner_reminders import get_or_create_settings

    settings = await get_or_create_settings(
        world["session"], world["class"].id, actor_id=world["manager"].id
    )
    assert settings.enabled is False
    assert settings.interval_hours == 8
    assert settings.next_send_at is None
    assert "{events}" in settings.message_template
