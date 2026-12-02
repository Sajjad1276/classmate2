"""Learner-facing video course and session browsing."""

from datetime import datetime, timezone
from html import escape
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from classmate.db.models import (
    AcademicYear,
    ClassGroup,
    ClassMembership,
    School,
    Subject,
    User,
    VideoCourse,
    VideoCourseClass,
    VideoProgress,
    VideoSession,
)
from classmate.services.permissions import user_can_access_class
from classmate.services.users import ensure_user

router = Router(name="videos")
logger = logging.getLogger(__name__)

COURSE_PAGE_SIZE = 6
SESSION_PAGE_SIZE = 8


async def _get_user(session: AsyncSession, telegram_user) -> User:
    return await ensure_user(
        session,
        telegram_id=telegram_user.id,
        username=telegram_user.username,
        full_name=telegram_user.full_name or telegram_user.first_name or "User",
        private_chat_started=True,
    )


async def _classes_for_user(
    session: AsyncSession, user: User
) -> list[tuple[int, str, str]]:
    if not user.is_active:
        return []
    rows = (
        await session.execute(
            select(ClassGroup.id, ClassGroup.name, School.name)
            .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
            .join(School, AcademicYear.school_id == School.id)
            .join(
                ClassMembership,
                (ClassMembership.class_id == ClassGroup.id)
                & (ClassMembership.user_id == user.id)
                & ClassMembership.is_active.is_(True),
            )
            .where(ClassGroup.is_active.is_(True), School.is_active.is_(True))
            .order_by(ClassGroup.name)
        )
    ).all()
    return [(class_id, class_name, school_name) for class_id, class_name, school_name in rows]


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _back(
    label: str = "‹ بازگشت به منوی اصلی", callback: str = "ui:home"
) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=label, callback_data=callback, style="danger")]


async def _show(
    target: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    *,
    edit: bool = False,
    close_reply_keyboard: bool = False,
) -> None:
    if edit:
        await target.edit_text(text, reply_markup=markup)
        return
    if close_reply_keyboard:
        try:
            placeholder = await target.answer("\u2063", reply_markup=ReplyKeyboardRemove())
            await placeholder.delete()
        except Exception:
            logger.debug("Could not remove learner reply keyboard", exc_info=True)
    await target.answer(text, reply_markup=markup)


async def _private_callback(callback: CallbackQuery) -> bool:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer(
            "ویدیو تدریس فقط از گفت‌وگوی خصوصی ربات در دسترسه.",
            show_alert=True,
        )
        return False
    return True


async def _render_class_picker(
    target: Message,
    session: AsyncSession,
    user: User,
    *,
    page: int = 0,
    edit: bool = False,
    close_reply_keyboard: bool = False,
) -> None:
    classes = await _classes_for_user(session, user)
    total_pages = max(1, (len(classes) + COURSE_PAGE_SIZE - 1) // COURSE_PAGE_SIZE)
    page = min(max(page, 0), total_pages - 1)
    visible = classes[page * COURSE_PAGE_SIZE : (page + 1) * COURSE_PAGE_SIZE]

    rows = [
        [
            InlineKeyboardButton(
                text=f"🏫 {name} · {school}"[:60],
                callback_data=f"v:k:{class_id}",
                style="primary",
            )
        ]
        for class_id, name, school in visible
    ]
    if page > 0:
        rows.append(
            [InlineKeyboardButton(text="‹ صفحه قبل", callback_data=f"v:classes:{page - 1}")]
        )
    if page + 1 < total_pages:
        rows.append(
            [InlineKeyboardButton(text="صفحه بعد ›", callback_data=f"v:classes:{page + 1}")]
        )
    rows.append(_back())

    await _show(
        target,
        "🎬 <b>ویدیو تدریس</b>\n\n"
        "کلاسی رو انتخاب کن تا دوره‌های آموزشی در دسترست نمایش داده بشن.",
        _markup(rows),
        edit=edit,
        close_reply_keyboard=close_reply_keyboard,
    )


async def _render_courses(
    target: Message,
    session: AsyncSession,
    user: User,
    class_id: int,
    *,
    page: int = 0,
    back_kind: str = "home",
    edit: bool = False,
    close_reply_keyboard: bool = False,
) -> None:
    if not await user_can_access_class(session, user, class_id):
        await _show(
            target, "دسترسی این کلاس برای حساب تو فعال نیست.", _markup([_back()]), edit=edit
        )
        return

    class_row = await session.scalar(
        select(ClassGroup).where(
            ClassGroup.id == class_id,
            ClassGroup.is_active.is_(True),
        )
    )
    if class_row is None:
        await _show(
            target, "این کلاس پیدا نشد یا دیگه فعال نیست.", _markup([_back()]), edit=edit
        )
        return

    query = (
        select(VideoCourse)
        .join(VideoCourseClass, VideoCourseClass.course_id == VideoCourse.id)
        .where(
            VideoCourseClass.class_id == class_id,
            VideoCourse.is_published.is_(True),
            VideoCourse.is_active.is_(True),
        )
    )
    total = await session.scalar(
        select(func.count()).select_from(query.order_by(None).subquery())
    ) or 0
    total_pages = max(1, (total + COURSE_PAGE_SIZE - 1) // COURSE_PAGE_SIZE)
    page = min(max(page, 0), total_pages - 1)
    courses = (
        await session.scalars(
            query.order_by(VideoCourse.title)
            .offset(page * COURSE_PAGE_SIZE)
            .limit(COURSE_PAGE_SIZE)
        )
    ).all()

    rows: list[list[InlineKeyboardButton]] = []
    if courses:
        course_ids = [course.id for course in courses]
        counts = dict(
            (
                await session.execute(
                    select(VideoSession.course_id, func.count(VideoSession.id))
                    .where(
                        VideoSession.course_id.in_(course_ids),
                        VideoSession.is_published.is_(True),
                        VideoSession.is_active.is_(True),
                    )
                    .group_by(VideoSession.course_id)
                )
            ).all()
        )
        completed = dict(
            (
                await session.execute(
                    select(VideoSession.course_id, func.count(VideoProgress.id))
                    .join(VideoProgress, VideoProgress.session_id == VideoSession.id)
                    .where(
                        VideoSession.course_id.in_(course_ids),
                        VideoSession.is_published.is_(True),
                        VideoSession.is_active.is_(True),
                        VideoProgress.user_id == user.id,
                        VideoProgress.completed_at.is_not(None),
                    )
                    .group_by(VideoSession.course_id)
                )
            ).all()
        )
        for course in courses:
            count = counts.get(course.id, 0)
            done = completed.get(course.id, 0)
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🎬 {course.title[:35]} · {done}/{count}"[:60],
                        callback_data=(
                            f"v:c:{class_id}:{course.id}:{page}:"
                            f"{'h' if back_kind == 'home' else 'c'}"
                        ),
                        style="primary",
                    )
                ]
            )

    back_code = "h" if back_kind == "home" else "c"
    if page > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text="‹ دوره‌های قبلی",
                    callback_data=f"v:kl:{class_id}:{page - 1}:{back_code}",
                )
            ]
        )
    if page + 1 < total_pages:
        rows.append(
            [
                InlineKeyboardButton(
                    text="دوره‌های بعدی ›",
                    callback_data=f"v:kl:{class_id}:{page + 1}:{back_code}",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="‹ انتخاب کلاس", callback_data="v:classes:0", style="danger")]
        if back_kind == "classes"
        else _back()
    )

    body = (
        f"🎬 <b>دوره‌های آموزشی</b>\n"
        f"🏫 {escape(class_row.name)}\n\n"
        f"{total} دوره منتشرشده وجود داره. دوره موردنظرت رو انتخاب کن."
        if total
        else (
            f"🎬 <b>ویدیو تدریس</b>\n"
            f"🏫 {escape(class_row.name)}\n\n"
            "هنوز دوره آموزشی منتشرشده‌ای برای این کلاس ثبت نشده."
        )
    )
    await _show(
        target,
        body,
        _markup(rows),
        edit=edit,
        close_reply_keyboard=close_reply_keyboard,
    )


async def _authorized_course(
    session: AsyncSession,
    user: User,
    class_id: int,
    course_id: int,
) -> VideoCourse | None:
    if not user.is_active or not await user_can_access_class(session, user, class_id):
        return None
    return await session.scalar(
        select(VideoCourse)
        .join(VideoCourseClass, VideoCourseClass.course_id == VideoCourse.id)
        .where(
            VideoCourse.id == course_id,
            VideoCourseClass.class_id == class_id,
            VideoCourse.is_published.is_(True),
            VideoCourse.is_active.is_(True),
        )
    )


def _duration(seconds: int | None) -> str:
    if not seconds or seconds <= 0:
        return "نامشخص"
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


async def _render_course(
    target: Message,
    session: AsyncSession,
    user: User,
    class_id: int,
    course_id: int,
    *,
    course_page: int = 0,
    session_page: int = 0,
    back_kind: str = "home",
    edit: bool = False,
) -> None:
    course = await _authorized_course(session, user, class_id, course_id)
    if course is None:
        await _show(
            target,
            "این دوره پیدا نشد یا دسترسی اون برای حساب تو فعال نیست.",
            _markup([_back()]),
            edit=edit,
        )
        return

    subject_name = None
    if course.subject_id is not None:
        subject_name = await session.scalar(
            select(Subject.name).where(Subject.id == course.subject_id)
        )

    session_filter = (
        VideoSession.course_id == course_id,
        VideoSession.is_published.is_(True),
        VideoSession.is_active.is_(True),
    )
    total = await session.scalar(
        select(func.count(VideoSession.id)).where(*session_filter)
    ) or 0
    total_duration = await session.scalar(
        select(func.coalesce(func.sum(VideoSession.duration_seconds), 0)).where(*session_filter)
    ) or 0
    completed = await session.scalar(
        select(func.count(VideoProgress.id))
        .join(VideoSession, VideoSession.id == VideoProgress.session_id)
        .where(
            *session_filter,
            VideoProgress.user_id == user.id,
            VideoProgress.completed_at.is_not(None),
        )
    ) or 0

    total_pages = max(1, (total + SESSION_PAGE_SIZE - 1) // SESSION_PAGE_SIZE)
    session_page = min(max(session_page, 0), total_pages - 1)
    lessons = (
        await session.scalars(
            select(VideoSession)
            .where(*session_filter)
            .order_by(VideoSession.sequence, VideoSession.id)
            .offset(session_page * SESSION_PAGE_SIZE)
            .limit(SESSION_PAGE_SIZE)
        )
    ).all()
    lesson_ids = [lesson.id for lesson in lessons]
    progress_rows = (
        await session.scalars(
            select(VideoProgress).where(
                VideoProgress.user_id == user.id,
                VideoProgress.session_id.in_(lesson_ids),
            )
        )
    ).all() if lesson_ids else []
    progress_by_session = {item.session_id: item for item in progress_rows}

    rows: list[list[InlineKeyboardButton]] = []
    back_code = "h" if back_kind == "home" else "c"
    for lesson in lessons:
        progress = progress_by_session.get(lesson.id)
        state = (
            "✅"
            if progress and progress.completed_at
            else "▶️"
            if progress and progress.last_sent_at
            else "○"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{state} {lesson.sequence:02d}. {lesson.title}"[:60],
                    callback_data=(
                        f"v:s:{class_id}:{course_id}:{lesson.id}:"
                        f"{course_page}:{session_page}:{back_code}"
                    ),
                    style="primary",
                )
            ]
        )

    if session_page > 0:
        rows.append(
            [
                InlineKeyboardButton(
                    text="‹ جلسات قبلی",
                    callback_data=(
                        f"v:c:{class_id}:{course_id}:{course_page}:"
                        f"{back_code}:{session_page - 1}"
                    ),
                )
            ]
        )
    if session_page + 1 < total_pages:
        rows.append(
            [
                InlineKeyboardButton(
                    text="جلسات بعدی ›",
                    callback_data=(
                        f"v:c:{class_id}:{course_id}:{course_page}:"
                        f"{back_code}:{session_page + 1}"
                    ),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="‹ بازگشت به دوره‌ها",
                callback_data=f"v:kl:{class_id}:{course_page}:{back_code}",
                style="danger",
            )
        ]
    )

    body = (
        f"🎬 <b>{escape(course.title)}</b>\n\n"
        f"{escape(course.description or 'توضیحی برای این دوره ثبت نشده.')}\n\n"
        + (f"📘 درس: <b>{escape(subject_name)}</b>\n" if subject_name else "")
        + (f"🎓 پایه: <b>{escape(course.grade)}</b>\n" if course.grade else "")
        + f"📚 تعداد جلسات: <b>{total}</b>\n"
        f"⏱ مجموع زمان: <b>{_duration(int(total_duration) if total_duration else None)}</b>\n"
        f"📈 پیشرفت تو: <b>{completed}/{total}</b> جلسه تکمیل‌شده"
    )
    if total == 0:
        body += "\n\nهنوز جلسه منتشرشده‌ای برای این دوره وجود نداره."
    await _show(target, body, _markup(rows), edit=edit)


async def _authorized_session(
    session: AsyncSession,
    user: User,
    class_id: int,
    course_id: int,
    session_id: int,
) -> tuple[VideoCourse, VideoSession] | None:
    course = await _authorized_course(session, user, class_id, course_id)
    if course is None:
        return None
    lesson = await session.scalar(
        select(VideoSession).where(
            VideoSession.id == session_id,
            VideoSession.course_id == course_id,
            VideoSession.is_published.is_(True),
            VideoSession.is_active.is_(True),
        )
    )
    return (course, lesson) if lesson is not None else None


@router.message(F.text.in_({"🎬 ویدیو تدریس", "ویدیو تدریس"}))
async def video_entry(message: Message, session: AsyncSession) -> None:
    if message.chat.type != "private":
        return
    user = await _get_user(session, message.from_user)
    if not user.is_active:
        await message.answer("حساب کاربری تو غیرفعاله.")
        return
    classes = await _classes_for_user(session, user)
    if not classes:
        await _show(
            message,
            "🎬 <b>ویدیو تدریس</b>\n\n"
            "برای دیدن دوره‌های آموزشی، ابتدا با کد دعوت وارد کلاست شو.",
            _markup([_back()]),
            close_reply_keyboard=True,
        )
    elif len(classes) == 1:
        await _render_courses(
            message,
            session,
            user,
            classes[0][0],
            close_reply_keyboard=True,
        )
    else:
        await _render_class_picker(
            message,
            session,
            user,
            close_reply_keyboard=True,
        )


@router.callback_query(F.data.regexp(r"^v:classes:[0-9]+$"))
async def video_classes_page(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    user = await _get_user(session, callback.from_user)
    page = int((callback.data or "").rsplit(":", 1)[-1])
    await _render_class_picker(callback.message, session, user, page=page, edit=True)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^v:k:[0-9]+$"))
async def video_select_class(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    user = await _get_user(session, callback.from_user)
    class_id = int((callback.data or "").rsplit(":", 1)[-1])
    if not await user_can_access_class(session, user, class_id):
        await callback.answer("عضویت فعال در این کلاس وجود نداره.", show_alert=True)
        return
    await _render_courses(
        callback.message, session, user, class_id, back_kind="classes", edit=True
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^v:kl:[0-9]+:[0-9]+:[hc]$"))
async def video_courses_page(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    _, _, class_id, page, back_code = (callback.data or "").split(":")
    user = await _get_user(session, callback.from_user)
    await _render_courses(
        callback.message,
        session,
        user,
        int(class_id),
        page=int(page),
        back_kind="home" if back_code == "h" else "classes",
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^v:c:[0-9]+:[0-9]+:[0-9]+:[hc](?::[0-9]+)?$"))
async def video_course_detail(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    parts = (callback.data or "").split(":")
    class_id, course_id, course_page = map(int, parts[2:5])
    back_code = parts[5]
    session_page = int(parts[6]) if len(parts) > 6 else 0
    user = await _get_user(session, callback.from_user)
    await _render_course(
        callback.message,
        session,
        user,
        class_id,
        course_id,
        course_page=course_page,
        session_page=session_page,
        back_kind="home" if back_code == "h" else "classes",
        edit=True,
    )
    await callback.answer()


async def _check_storage_access(
    callback: CallbackQuery,
    lesson: VideoSession,
    *,
    back_callback: str,
) -> bool:
    """Fail early with an actionable message if the learner bot cannot read the private channel."""
    try:
        bot_user = await callback.bot.get_me()
        member = await callback.bot.get_chat_member(lesson.storage_chat_id, bot_user.id)
    except TelegramAPIError:
        logger.exception(
            "Learner bot cannot inspect video storage channel",
            extra={"video_session_id": lesson.id, "storage_chat_id": lesson.storage_chat_id},
        )
        await callback.message.edit_text(
            "⚠️ ربات اصلی ClassMate به کانال مخزن دسترسی ندارد. "
            "مدیر باید همین ربات دانش‌آموزی را به کانال خصوصی اضافه کند "
            "و دسترسی ادمین آن را فعال کند. "
            "کد خطا: <code>VIDEO_STORAGE_ACCESS</code>.",
            parse_mode="HTML",
            reply_markup=_markup([_back("‹ بازگشت به جلسات", back_callback)]),
        )
        await callback.answer("ربات دانش‌آموزی به کانال مخزن دسترسی ندارد.", show_alert=True)
        return False

    if member.status not in {"administrator", "creator"}:
        logger.warning(
            "Learner bot is not an administrator in the video storage channel",
            extra={
                "video_session_id": lesson.id,
                "storage_chat_id": lesson.storage_chat_id,
                "bot_chat_status": member.status,
            },
        )
        await callback.message.edit_text(
            "⚠️ ربات اصلی ClassMate در کانال مخزن ادمین نیست. "
            "مدیر باید ربات دانش‌آموزی را به‌عنوان ادمین کانال خصوصی اضافه کند. "
            "کد خطا: <code>VIDEO_STORAGE_ACCESS</code>.",
            parse_mode="HTML",
            reply_markup=_markup([_back("‹ بازگشت به جلسات", "v:c:0:0:0:h")]),
        )
        await callback.answer("دسترسی ربات به کانال مخزن کامل نیست.", show_alert=True)
        return False
    return True


@router.callback_query(F.data.regexp(r"^v:s:[0-9]+:[0-9]+:[0-9]+:[0-9]+:[0-9]+:[hc]$"))
async def open_video_session(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    parts = (callback.data or "").split(":")
    class_id, course_id, session_id, course_page, session_page = map(int, parts[2:7])
    back_code = parts[7]
    user = await _get_user(session, callback.from_user)
    authorized = await _authorized_session(
        session, user, class_id, course_id, session_id
    )
    if authorized is None:
        await callback.answer(
            "این جلسه پیدا نشد یا دسترسی اون برای تو فعال نیست.",
            show_alert=True,
        )
        return
    course, lesson = authorized

    back = (
        f"v:c:{class_id}:{course_id}:{course_page}:"
        f"{back_code}:{session_page}"
    )
    if not await _check_storage_access(callback, lesson, back_callback=back):
        return

    try:
        await callback.bot.copy_message(
            chat_id=callback.message.chat.id,
            from_chat_id=lesson.storage_chat_id,
            message_id=lesson.storage_message_id,
        )
    except TelegramAPIError as exc:
        logger.exception(
            "Unable to copy teaching video from storage channel",
            extra={
                "video_session_id": session_id,
                "course_id": course_id,
                "storage_chat_id": lesson.storage_chat_id,
                "storage_message_id": lesson.storage_message_id,
                "telegram_error": str(exc)[:500],
            },
        )
        back = (
            f"v:c:{class_id}:{course_id}:{course_page}:"
            f"{back_code}:{session_page}"
        )
        error_text = str(exc).casefold()
        if "message to copy not found" in error_text or "message_id_invalid" in error_text:
            explanation = (
                "پیام ویدیوی این جلسه در کانال مخزن پیدا نشد یا حذف شده است. "
                "مدیر باید جلسه را دوباره بارگذاری کند. کد خطا: "
                "<code>VIDEO_STORAGE_MESSAGE</code>."
            )
        elif any(term in error_text for term in ("chat not found", "not a member", "not enough rights", "forbidden")):
            explanation = (
                "ربات اصلی ClassMate اجازه خواندن کانال مخزن را ندارد. "
                "مدیر باید ربات دانش‌آموزی را به‌عنوان ادمین کانال خصوصی اضافه کند. "
                "کد خطا: <code>VIDEO_STORAGE_ACCESS</code>."
            )
        else:
            explanation = (
                "تلگرام نتوانست پیام ویدیو را کپی کند. مدیر سامانه باید شناسه پیام "
                "و دسترسی کانال مخزن را بررسی کند. کد خطا: "
                "<code>VIDEO_STORAGE_COPY</code>."
            )
        await callback.message.edit_text(
            f"⚠️ {explanation}",
            parse_mode="HTML",
            reply_markup=_markup(
                [
                    [
                        InlineKeyboardButton(
                            text="‹ بازگشت به جلسات",
                            callback_data=back,
                            style="danger",
                        )
                    ]
                ]
            ),
        )
        await callback.answer("ارسال ویدیو ناموفق بود.", show_alert=True)
        return

    now = datetime.now(timezone.utc)
    progress = await session.scalar(
        select(VideoProgress).where(
            VideoProgress.user_id == user.id,
            VideoProgress.session_id == lesson.id,
        )
    )
    if progress is None:
        progress = VideoProgress(
            user_id=user.id,
            session_id=lesson.id,
            last_sent_at=now,
        )
        session.add(progress)
    else:
        progress.last_sent_at = now
    await session.flush()

    back = (
        f"v:c:{class_id}:{course_id}:{course_page}:"
        f"{back_code}:{session_page}"
    )
    controls = []
    if progress.completed_at is None:
        controls.append(
            [
                InlineKeyboardButton(
                    text="✅ تکمیل این جلسه",
                    callback_data=(
                        f"v:d:{class_id}:{course_id}:{session_id}:"
                        f"{course_page}:{session_page}:{back_code}"
                    ),
                    style="success",
                )
            ]
        )
    else:
        controls.append(
            [InlineKeyboardButton(text="✅ این جلسه تکمیل شده", callback_data=back)]
        )
    controls.append(
        [
            InlineKeyboardButton(
                text="‹ بازگشت به جلسات",
                callback_data=back,
                style="danger",
            )
        ]
    )
    await callback.bot.send_message(
        chat_id=callback.message.chat.id,
        text=(
            f"🎬 ویدیوی <b>{escape(lesson.title)}</b> از دوره "
            f"<b>{escape(course.title)}</b> ارسال شد.\n\n"
            + (f"{escape(lesson.description)}\n\n" if lesson.description else "")
            + "پس از مشاهده کامل، دکمه «تکمیل این جلسه» رو بزن تا پیشرفتت ثبت بشه."
        ),
        reply_markup=_markup(controls),
        parse_mode="HTML",
    )
    try:
        await callback.message.delete()
    except Exception:
        logger.debug("Could not delete old video session panel", exc_info=True)
    await callback.answer("ویدیو ارسال شد.")


@router.callback_query(F.data.regexp(r"^v:d:[0-9]+:[0-9]+:[0-9]+:[0-9]+:[0-9]+:[hc]$"))
async def complete_video_session(callback: CallbackQuery, session: AsyncSession) -> None:
    if not await _private_callback(callback):
        return
    parts = (callback.data or "").split(":")
    class_id, course_id, session_id, course_page, session_page = map(int, parts[2:7])
    back_code = parts[7]
    user = await _get_user(session, callback.from_user)
    if await _authorized_session(
        session, user, class_id, course_id, session_id
    ) is None:
        await callback.answer(
            "این جلسه پیدا نشد یا دسترسی اون برای تو فعال نیست.",
            show_alert=True,
        )
        return

    progress = await session.scalar(
        select(VideoProgress).where(
            VideoProgress.user_id == user.id,
            VideoProgress.session_id == session_id,
        )
    )
    if progress is None or progress.last_sent_at is None:
        await callback.answer(
            "ابتدا ویدیوی جلسه رو از ربات دریافت کن.",
            show_alert=True,
        )
        return
    if progress.completed_at is None:
        progress.completed_at = datetime.now(timezone.utc)
        await session.flush()

    back = (
        f"v:c:{class_id}:{course_id}:{course_page}:"
        f"{back_code}:{session_page}"
    )
    await callback.message.edit_text(
        "✅ <b>جلسه با موفقیت تکمیل شد.</b>\n\nپیشرفت آموزشی تو ذخیره شد.",
        reply_markup=_markup(
            [
                [
                    InlineKeyboardButton(
                        text="‹ بازگشت به جلسات",
                        callback_data=back,
                        style="danger",
                    )
                ]
            ]
        ),
    )
    await callback.answer("پیشرفت ذخیره شد.")
