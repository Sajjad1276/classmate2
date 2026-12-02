from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from classmate.bot.handlers.videos import complete_video_session, open_video_session
from classmate.bot.keyboards import main_menu
from classmate.db.models import VideoCourse, VideoCourseClass, VideoProgress, VideoSession


def test_main_menu_replaces_education_section_with_video_teaching():
    labels = [button.text for row in main_menu().keyboard for button in row]
    assert "🎬 ویدیو تدریس" in labels
    assert "📚 بخش آموزشی" not in labels
    assert labels.index("🎬 ویدیو تدریس") == 1


async def _seed_video(world):
    session = world["session"]
    course = VideoCourse(
        title="ریاضی دهم",
        description="فصل مثلثات",
        is_published=True,
        is_active=True,
    )
    session.add(course)
    await session.flush()
    session.add(
        VideoCourseClass(
            course_id=course.id,
            class_id=world["class"].id,
        )
    )
    lesson = VideoSession(
        course_id=course.id,
        sequence=1,
        title="زاویه‌های خاص",
        storage_chat_id=-1001234567890,
        storage_message_id=345,
        duration_seconds=900,
        is_published=True,
        is_active=True,
    )
    session.add(lesson)
    await session.flush()
    return course, lesson


def _telegram_user(user):
    return SimpleNamespace(
        id=user.telegram_id,
        username=user.username,
        full_name=user.full_name,
        first_name=user.full_name,
    )


@pytest.mark.asyncio
async def test_session_is_copied_from_storage_channel_and_progress_is_recorded(world):
    course, lesson = await _seed_video(world)
    student = world["student"]
    bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(id=990001)),
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="administrator")),
        copy_message=AsyncMock(return_value=SimpleNamespace(message_id=999)),
        send_message=AsyncMock(),
    )
    callback = SimpleNamespace(
        data=f"v:s:{world['class'].id}:{course.id}:{lesson.id}:0:0:h",
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private", id=student.telegram_id),
            edit_text=AsyncMock(),
            delete=AsyncMock(),
        ),
        from_user=_telegram_user(student),
        bot=bot,
        answer=AsyncMock(),
    )

    await open_video_session(callback, world["session"])

    bot.copy_message.assert_awaited_once_with(
        chat_id=student.telegram_id,
        from_chat_id=-1001234567890,
        message_id=345,
    )
    progress = await world["session"].scalar(
        select(VideoProgress).where(
            VideoProgress.user_id == student.id,
            VideoProgress.session_id == lesson.id,
        )
    )
    assert progress is not None
    assert progress.last_sent_at is not None
    assert progress.completed_at is None
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_copy_shows_actionable_error_when_student_bot_is_not_channel_admin(world):
    course, lesson = await _seed_video(world)
    student = world["student"]
    bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(id=990001)),
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="left")),
        copy_message=AsyncMock(),
    )
    callback = SimpleNamespace(
        data=f"v:s:{world['class'].id}:{course.id}:{lesson.id}:0:0:h",
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private", id=student.telegram_id),
            edit_text=AsyncMock(),
            delete=AsyncMock(),
        ),
        from_user=_telegram_user(student),
        bot=bot,
        answer=AsyncMock(),
    )

    await open_video_session(callback, world["session"])

    bot.get_chat_member.assert_awaited_once_with(lesson.storage_chat_id, 990001)
    bot.copy_message.assert_not_awaited()
    callback.message.edit_text.assert_awaited_once()
    rendered = callback.message.edit_text.await_args.args[0]
    assert "VIDEO_STORAGE_ACCESS" in rendered
    assert "ادمین" in rendered
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_copy_rejects_user_without_class_membership(world):
    course, lesson = await _seed_video(world)
    outsider = SimpleNamespace(
        id=808080,
        username="outsider",
        full_name="کاربر خارج از کلاس",
        first_name="کاربر",
    )
    callback = SimpleNamespace(
        data=f"v:s:{world['class'].id}:{course.id}:{lesson.id}:0:0:h",
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private", id=outsider.id),
        ),
        from_user=outsider,
        bot=SimpleNamespace(copy_message=AsyncMock()),
        answer=AsyncMock(),
    )

    await open_video_session(callback, world["session"])

    callback.bot.copy_message.assert_not_awaited()
    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_session_cannot_be_marked_complete_before_delivery(world):
    course, lesson = await _seed_video(world)
    student = world["student"]
    callback = SimpleNamespace(
        data=f"v:d:{world['class'].id}:{course.id}:{lesson.id}:0:0:h",
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private", id=student.telegram_id),
            edit_text=AsyncMock(),
        ),
        from_user=_telegram_user(student),
        answer=AsyncMock(),
    )

    await complete_video_session(callback, world["session"])

    callback.message.edit_text.assert_not_awaited()
    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_completion_is_idempotent_after_video_delivery(world):
    course, lesson = await _seed_video(world)
    student = world["student"]
    world["session"].add(
        VideoProgress(
            user_id=student.id,
            session_id=lesson.id,
            last_sent_at=datetime.now(timezone.utc),
        )
    )
    await world["session"].flush()
    callback = SimpleNamespace(
        data=f"v:d:{world['class'].id}:{course.id}:{lesson.id}:0:0:h",
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private", id=student.telegram_id),
            edit_text=AsyncMock(),
        ),
        from_user=_telegram_user(student),
        answer=AsyncMock(),
    )

    await complete_video_session(callback, world["session"])
    row = await world["session"].scalar(
        select(VideoProgress).where(
            VideoProgress.user_id == student.id,
            VideoProgress.session_id == lesson.id,
        )
    )
    assert row is not None and row.completed_at is not None
    completed_at = row.completed_at

    await complete_video_session(callback, world["session"])
    assert row.completed_at == completed_at
    assert callback.message.edit_text.await_count == 2
