"""Learner-facing navigation and class-scoped educational views."""

import asyncio
import logging
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from classmate.bot.keyboards import (
    cancel_kb,
    class_picker,
    information_menu,
    education_result_kb,
    main_menu,
    more_menu,
)
from classmate.bot.states import JoinForm
from classmate.db.models import (
    AcademicYear,
    ClassGroup,
    ClassMembership,
    School,
    Subject,
    TimetableEntry,
    User,
)
from classmate.domain.dates import jalali_date, jalali_datetime
from classmate.services.permissions import get_class_with_school, is_class_manager, user_can_access_class
from classmate.services.records import list_exams, list_homework, list_reports
from classmate.services.users import ensure_user

router = Router(name="ui")
logger = logging.getLogger(__name__)
LINE_BREAK = chr(10)
WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]


async def render_panel(message: Message, text: str, markup) -> None:
    cleanup = await message.answer("\u2063", reply_markup=ReplyKeyboardRemove())
    try:
        await asyncio.sleep(0.1)
        await cleanup.delete()
    except Exception:
        logger.debug("keyboard cleanup failed", exc_info=True)
    await message.answer(text, reply_markup=markup)


async def delete_panel(message: Message) -> None:
    try:
        await message.delete()
    except Exception:
        logger.debug("panel deletion failed", exc_info=True)


async def get_user(session: AsyncSession, tg, private: bool = False) -> User:
    return await ensure_user(
        session,
        telegram_id=tg.id,
        username=tg.username,
        full_name=tg.full_name or tg.first_name or "User",
        private_chat_started=private,
    )


async def classes_for_user(session: AsyncSession, user: User) -> list[tuple[int, str, str]]:
    if not user.is_active:
        return []
    rows = (
        await session.execute(
            select(ClassGroup, School)
            .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
            .join(School, AcademicYear.school_id == School.id)
            .join(
                ClassMembership,
                (ClassMembership.class_id == ClassGroup.id)
                & (ClassMembership.user_id == user.id)
                & ClassMembership.is_active.is_(True),
            )
            .where(ClassGroup.is_active.is_(True), School.is_active.is_(True))
            .distinct()
            .order_by(ClassGroup.name)
        )
    ).all()
    return [(cls.id, cls.name, school.name) for cls, school in rows]


async def menu_for(session: AsyncSession, user: User):
    return main_menu(is_owner=bool(user.is_platform_admin))


async def ask_class(
    message: Message,
    session: AsyncSession,
    action: str,
    user: User,
    *,
    back_callback: str | None = None,
) -> None:
    classes = await classes_for_user(session, user)
    if not classes:
        await message.answer("هنوز عضو هیچ کلاسی نیستی. برای شروع، با کد دعوت وارد کلاست شو.")
        return
    if len(classes) == 1:
        await run_view(message, session, action, classes[0][0], user, back_callback=back_callback)
        return
    await render_panel(
        message,
        "🏫 کلاسی که می‌خوای ببینی رو انتخاب کن:",
        class_picker(classes, action=action, back_callback=back_callback),
    )


async def _result(target: Message, text: str, back_callback: str | None = None) -> None:
    await render_panel(target, text, education_result_kb(back_callback))


async def run_view(
    target: Message,
    session: AsyncSession,
    action: str,
    class_id: int,
    user: User,
    *,
    back_callback: str | None = None,
) -> None:
    if not await user_can_access_class(session, user, class_id):
        await _result(target, "دسترسی این کلاس برای حساب تو فعّال نیست.", back_callback)
        return
    ctx = await get_class_with_school(session, class_id)
    if ctx is None:
        await _result(target, "این کلاس پیدا نشد یا دیگه فعال نیست.", back_callback)
        return
    cls, _, school = ctx
    today = datetime.now(ZoneInfo(school.timezone)).date()
    if action == "homework":
        rows = await list_homework(session, class_id)
        text = f"📚 <b>تکالیف — {escape(cls.name)}</b>" + (
            "\n"
            + "\n".join(
                f"• <b>{escape(s.name)}</b> — {escape(h.title)}\n  {escape(h.description)}\n  موعد: {jalali_date(h.due_on)}"
                for h, s in rows
            )
            if rows
            else "\nفعلاً تکلیف تأییدشده‌ای برای نمایش نداریم."
        )
    elif action == "exams":
        rows = await list_exams(session, class_id)
        text = f"📝 <b>امتحانات — {escape(cls.name)}</b>" + (
            "\n"
            + "\n".join(
                f"• <b>{escape(s.name)}</b> — {escape(e.title)}\n  {escape(e.scope or '—')}\n  {jalali_datetime(e.scheduled_at, school.timezone)}"
                for e, s in rows
            )
            if rows
            else "\nفعلاً امتحانی برای نمایش وجود نداره."
        )
    elif action == "today":
        rows = await list_reports(session, class_id, today)
        text = f"📋 <b>گزارش‌های امروز — {escape(cls.name)}</b>" + (
            "\n" + "\n".join(f"• {escape(r.title or 'گزارش')}\n{escape(r.body)}" for r in rows)
            if rows
            else "\nبرای امروز گزارشی ثبت نشده."
        )
    elif action == "week":
        rows = (
            await session.execute(
                select(TimetableEntry, Subject)
                .join(Subject, TimetableEntry.subject_id == Subject.id)
                .where(TimetableEntry.class_id == class_id)
                .order_by(TimetableEntry.weekday, TimetableEntry.period)
            )
        ).all()
        text = f"📅 <b>برنامه — {escape(cls.name)}</b>" + (
            "\n"
            + "\n".join(
                f"{WEEKDAYS[e.weekday]} · زنگ {e.period}: {escape(s.name)}" for e, s in rows
            )
            if rows
            else "\nبرنامه کلاسی هنوز ثبت نشده."
        )
    else:
        return
    await _result(target, text, back_callback)


@router.message(F.text.in_({"❌ انصراف"}))
async def btn_cancel(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await message.answer(
        "عملیات لغو شد. هر زمان خواستی می‌تونی دوباره شروع کنی.",
        reply_markup=await menu_for(
            session,
            await get_user(session, message.from_user, private=message.chat.type == "private"),
        ),
    )


async def _render_my_classes(
    message: Message,
    session: AsyncSession,
    user: User,
    *,
    page: int = 0,
) -> None:
    classes = await classes_for_user(session, user)
    page_size = 6
    total = len(classes)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(page, 0), total_pages - 1)

    if not classes:
        await render_panel(
            message,
            "🏫 <b>کلاس‌های من</b>\n\nهنوز عضو هیچ کلاسی نیستی. با کد دعوت وارد کلاست شو.",
            education_result_kb("ui:home"),
        )
        return

    start = page * page_size
    visible = classes[start : start + page_size]
    visible_ids = [class_id for class_id, _, _ in visible]
    linked_ids = set(
        await session.scalars(
            select(ClassGroup.id).where(
                ClassGroup.id.in_(visible_ids),
                ClassGroup.group_chat_id.is_not(None),
            )
        )
    )

    buttons = []
    lines = [
        "🏫 <b>کلاس‌های من</b>",
        f"کلاس‌های {start + 1} تا {start + len(visible)} از {total}",
        "",
    ]
    for class_id, class_name, school_name in visible:
        lines.append(f"• <b>{escape(class_name)}</b> — {escape(school_name)}")
        if await is_class_manager(session, user, class_id):
            label = "🛠 مدیریت گروه" if class_id in linked_ids else "🔗 ثبت گروه"
            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"{label} · {class_name[:34]}",
                        callback_data=f"group:manage:{class_id}:classes:{page}",
                        style="primary",
                    )
                ]
            )

    if not buttons:
        lines.append("\nبرای این کلاس‌ها دسترسی مدیریت گروه نداری.")
    if page > 0:
        buttons.append([
            InlineKeyboardButton(text="‹ کلاس‌های قبلی", callback_data=f"ui:classes:{page - 1}")
        ])
    if page + 1 < total_pages:
        buttons.append([
            InlineKeyboardButton(text="کلاس‌های بعدی ›", callback_data=f"ui:classes:{page + 1}")
        ])
    buttons.append(
        [InlineKeyboardButton(text="‹ بازگشت به منوی اصلی", callback_data="ui:home", style="danger")]
    )

    await render_panel(
        message,
        "\n".join(lines),
        InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.message(F.text.in_({"🏫 کلاس‌های من", "کلاس‌های من"}))
async def btn_classes(message: Message, session: AsyncSession) -> None:
    if message.chat.type != "private":
        return
    user = await get_user(session, message.from_user, private=True)
    await _render_my_classes(message, session, user, page=0)


@router.callback_query(F.data.regexp(r"^ui:classes(?::[0-9]+)?$"))
async def cb_my_classes(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    user = await get_user(session, callback.from_user, private=True)
    parts = (callback.data or "").split(":")
    page = int(parts[2]) if len(parts) > 2 else 0
    await callback.answer()
    await delete_panel(callback.message)
    await _render_my_classes(callback.message, session, user, page=page)

@router.message(F.text.in_({"🏫 کلاس‌ها", "مدیریت کلاس‌ها"}))
async def owner_classes_message(message: Message, session: AsyncSession) -> None:
    if message.chat.type != "private":
        return
    user = await get_user(session, message.from_user, private=True)
    if not user.is_platform_admin:
        await message.answer("این بخش فقط برای مالک سامانه فعاله.")
        return
    await _render_owner_classes(message, session, page=0)


async def _render_owner_classes(message: Message, session: AsyncSession, *, page: int) -> None:
    page_size = 8
    total = await session.scalar(
        select(func.count(ClassGroup.id))
        .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
        .join(School, AcademicYear.school_id == School.id)
        .where(ClassGroup.is_active.is_(True), School.is_active.is_(True))
    ) or 0
    rows = (await session.execute(
        select(ClassGroup, AcademicYear, School)
        .join(AcademicYear, ClassGroup.academic_year_id == AcademicYear.id)
        .join(School, AcademicYear.school_id == School.id)
        .where(ClassGroup.is_active.is_(True), School.is_active.is_(True))
        .order_by(School.name, AcademicYear.name, ClassGroup.name)
        .offset(page * page_size).limit(page_size)
    )).all()
    buttons = [
        [InlineKeyboardButton(
            text=f"🏫 {cls.name[:34]}",
            callback_data=f"owner:class:{cls.id}",
        )]
        for cls, year, school in rows
    ]
    if page > 0:
        buttons.append([
            InlineKeyboardButton(text="‹ قبلی", callback_data=f"owner:classes:{page-1}")
        ])
    if (page + 1) * page_size < total:
        buttons.append([
            InlineKeyboardButton(text="بعدی ›", callback_data=f"owner:classes:{page+1}")
        ])
    await render_panel(
        message,
        f"🏫 <b>کلاس‌ها</b>{LINE_BREAK}{LINE_BREAK}تعداد کلاس‌های فعال: <b>{total}</b>{LINE_BREAK}"
        "برای دیدن جزئیات یا مدیریت گروه، کلاس موردنظر رو انتخاب کن.",
        InlineKeyboardMarkup(inline_keyboard=buttons + [[InlineKeyboardButton(text="‹ بازگشت به امکانات بیشتر", callback_data="ui:more", style="danger")]]),
    )


@router.callback_query(F.data.regexp(r"^owner:classes(?::[0-9]+)?$"))
async def owner_classes_callback(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    user = await get_user(session, callback.from_user, private=True)
    if not user.is_platform_admin:
        await callback.answer("دسترسی مالک سامانه لازم است.", show_alert=True)
        return
    page = int((callback.data or "").rsplit(":", 1)[-1]) if ":" in (callback.data or "") else 0
    await callback.answer()
    await delete_panel(callback.message)
    await _render_owner_classes(callback.message, session, page=page)


@router.callback_query(F.data.regexp(r"^owner:class:[0-9]+$"))
async def owner_class_detail(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    user = await get_user(session, callback.from_user, private=True)
    if not user.is_platform_admin:
        await callback.answer("دسترسی مالک سامانه لازم است.", show_alert=True)
        return
    class_id = int((callback.data or "").rsplit(":", 1)[-1])
    context = await get_class_with_school(session, class_id)
    if context is None:
        await callback.answer("کلاس فعال پیدا نشد.", show_alert=True)
        return
    cls, year, school = context
    group_status = (
        f"متصل: <b>{escape(cls.group_chat_title or str(cls.group_chat_id))}</b>{LINE_BREAK}"
        f"شناسه گروه: <code>{cls.group_chat_id}</code>"
        if cls.group_chat_id is not None else "هنوز گروهی به این کلاس وصل نشده."
    )
    text = (
        f"🏫 <b>{escape(cls.name)}</b>{LINE_BREAK}{LINE_BREAK}"
        f"مدرسه: {escape(school.name)}{LINE_BREAK}"
        f"سال تحصیلی: {escape(year.name)}{LINE_BREAK}"
        f"پایه: {escape(cls.grade)}{LINE_BREAK}"
        f"شعبه: {escape(cls.section or '—')}{LINE_BREAK}"
        f"وضعیت: {'فعال' if cls.is_active else 'غیرفعال'}{LINE_BREAK}{LINE_BREAK}"
        f"🔗 <b>وضعیت گروه</b>{LINE_BREAK}{group_status}"
    )
    await callback.answer()
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=("🛠 مدیریت گروه" if cls.group_chat_id is not None else "🔗 ثبت گروه"), callback_data=f"group:manage:{class_id}:owner", style="success")],
            [InlineKeyboardButton(text="‹ بازگشت به کلاس‌ها", callback_data="owner:classes:0", style="danger")],
        ]),
    )


@router.message(F.text.in_({"📅 تقویم کلاس", "تقویم کلاس"}))
async def btn_calendar(message: Message, session: AsyncSession) -> None:
    if message.chat.type != "private":
        return
    user = await get_user(session, message.from_user, private=True)
    await _open_calendar(message, session, user, back_callback="ui:home")


@router.message(F.text.in_({"📝 امتحانات", "امتحانات"}))
async def btn_exams(message: Message, session: AsyncSession) -> None:
    if message.chat.type == "private":
        await ask_class(
            message,
            session,
            "exams",
            await get_user(session, message.from_user, private=True),
            back_callback="ui:home",
        )


@router.message(F.text.in_({"📚 تکالیف", "تکالیف"}))
async def btn_homework(message: Message, session: AsyncSession) -> None:
    if message.chat.type == "private":
        await ask_class(
            message,
            session,
            "homework",
            await get_user(session, message.from_user, private=True),
            back_callback="ui:home",
        )


@router.message(F.text.in_({"📋 گزارش‌های کلاسی", "گزارش‌های کلاسی"}))
async def btn_reports(message: Message, session: AsyncSession) -> None:
    if message.chat.type == "private":
        await ask_class(
            message,
            session,
            "today",
            await get_user(session, message.from_user, private=True),
            back_callback="ui:home",
        )


async def _open_calendar(
    message: Message,
    session: AsyncSession,
    user: User,
    *,
    back_callback: str | None = None,
) -> None:
    classes = await classes_for_user(session, user)
    if not classes:
        await message.answer("برای دیدن تقویم، اول با کد دعوت وارد کلاست شو.")
    elif len(classes) == 1:
        from classmate.bot.handlers.phase1 import _render_calendar

        await _render_calendar(
            message,
            session,
            classes[0][0],
            classes[0][1],
            back_callback=back_callback,
        )
    else:
        await render_panel(
            message,
            "🏫 کلاسی که می‌خوای تقویمش رو ببینی انتخاب کن:",
            class_picker(classes, action="calendar", back_callback=back_callback),
        )


@router.message(F.text.in_({"📚 بخش آموزشی", "بخش آموزشی"}))
async def btn_education_menu(message: Message) -> None:
    if message.chat.type != "private":
        return
    await render_panel(
        message,
        "📚 <b>بخش آموزشی</b>\n\nدرس‌ها و اطلاعات آموزشی کلاست رو از اینجا دنبال کن. یکی از بخش‌ها رو انتخاب کن:",
        information_menu(),
    )


def _more_menu_text(*, is_owner: bool) -> str:
    if is_owner:
        return (
            "🧰 <b>امکانات بیشتر</b>\n\n"
            "⚙️ <b>مدیریت سامانه</b>\n"
            "کلاس‌ها، برنامه و یادآوری‌ها و پیام همگانی رو از این بخش مدیریت کن.\n\n"
            "👤 <b>تنظیمات و راهنما</b>\n"
            "تنظیم اعلان‌ها، راهنما و پشتیبانی هم همین‌جاست."
        )
    return (
        "🧰 <b>امکانات بیشتر</b>\n\n"
        "تنظیمات اعلان‌ها، راهنمای استفاده و راه ارتباط با پشتیبانی رو از این بخش پیدا می‌کنی."
    )


@router.message(F.text.in_({"🧰 امکانات بیشتر", "امکانات بیشتر"}))
async def btn_more_menu(message: Message, session: AsyncSession) -> None:
    if message.chat.type != "private":
        return
    user = await get_user(session, message.from_user, private=True)
    await render_panel(
        message,
        _more_menu_text(is_owner=bool(user.is_platform_admin)),
        more_menu(is_owner=bool(user.is_platform_admin)),
    )


@router.callback_query(F.data == "ui:more")
async def cb_more_menu(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    user = await get_user(session, callback.from_user, private=True)
    await callback.answer()
    await delete_panel(callback.message)
    await render_panel(
        callback.message,
        _more_menu_text(is_owner=bool(user.is_platform_admin)),
        more_menu(is_owner=bool(user.is_platform_admin)),
    )


@router.callback_query(F.data.in_({"more:help", "more:support"}))
async def cb_more_information(callback: CallbackQuery) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    if callback.data == "more:help":
        text = (
            "❓ <b>راهنمای ClassMate</b>\n\n"
            "برای دیدن برنامه و کارهای پیش‌رو، «📊 وضعیت امروز» رو باز کن.\n"
            "از «📚 بخش آموزشی» تقویم، امتحان‌ها، تکالیف و اطلاعیه‌ها رو دنبال کن.\n"
            "برای دیدن کلاس‌هات یا عضویت در کلاس جدید، از «🏫 کلاس‌های من» و «🔑 ورود با کد دعوت» استفاده کن."
        )
    else:
        text = (
            "🆘 <b>پشتیبانی ClassMate</b>\n\n"
            "به مشکلی برخوردی یا پیشنهادی برای بهتر شدن ربات داری؟ از این راه با پشتیبانی در ارتباط باش:\n"
            "🗣️ @Mizanup"
        )
    await callback.message.edit_text(
        text,
        reply_markup=education_result_kb("ui:more"),
    )
    await callback.answer()

@router.message(F.text.in_({"🔑 ورود با کد دعوت", "عضویت با کد"}))
async def btn_join(message: Message, state: FSMContext) -> None:
    if message.chat.type == "private":
        await state.set_state(JoinForm.code)
        await message.answer("🔑 کد دعوت کلاست رو بفرست:", reply_markup=cancel_kb())


@router.message(F.text.in_({"❓ راهنما", "❓ راهنمای استفاده", "راهنما"}))
async def btn_help(message: Message, session: AsyncSession) -> None:
    await message.answer(
        "<b>راهنمای ClassMate</b>\n\n"
        "با کد دعوت وارد کلاست شو. بعد از عضویت، برنامه، تکالیف، امتحان‌ها و اطلاعیه‌ها رو از پنل دنبال کن.\n\n"
        "برای گزارش مشکل یا ثبت پیشنهاد، از طریق آیدی زیر با پشتیبانی در ارتباط باش:\n"
        "🗣️ @Mizanup",
        reply_markup=await menu_for(
            session,
            await get_user(session, message.from_user, private=message.chat.type == "private"),
        ),
    )


@router.message(F.text.in_({"🆘 پشتیبانی", "پشتیبانی"}))
async def btn_support(message: Message, session: AsyncSession) -> None:
    user = await get_user(session, message.from_user, private=message.chat.type == "private")
    await message.answer(
        "برای پیگیری مشکل یا ثبت پیشنهاد، از طریق این آیدی با پشتیبانی در ارتباط باش:\n"
        "🗣️ @Mizanup",
        reply_markup=await menu_for(session, user),
    )


@router.callback_query(F.data == "ui:home")
async def cb_home(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    if callback.message is None:
        return
    await state.clear()
    await delete_panel(callback.message)
    await callback.message.answer(
        "🏠 <b>منوی اصلی</b>",
        reply_markup=await menu_for(
            session, await get_user(session, callback.from_user, private=True)
        ),
    )
    await callback.answer()


@router.callback_query(F.data == "ui:back")
async def cb_back(callback: CallbackQuery, session: AsyncSession) -> None:
    """Return to the information panel without exposing a main-menu button."""
    if callback.message is None:
        return
    await delete_panel(callback.message)
    await callback.message.answer("📚 <b>بخش آموزشی</b>", reply_markup=information_menu())
    await callback.answer()


@router.callback_query(F.data.startswith("edu:notice:"))
async def cb_education_notice(callback: CallbackQuery) -> None:
    await callback.answer(
        "این بخش هنوز فعال نشده. وقتی آماده بشه، از همین‌جا در دسترست قرار می‌گیره.",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("info:"))
async def cb_information(callback: CallbackQuery, session: AsyncSession) -> None:
    """Open read-only class information panels from inline buttons."""
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این بخش رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    _, action, *context = callback.data.split(":")
    parent = context[0] if context else None
    back_callback = {
        "dashboard": "dashboard:today",
        "menu": "info:menu",
    }.get(parent)
    user = await get_user(session, callback.from_user, private=True)
    if action == "menu":
        await delete_panel(callback.message)
        await callback.message.answer("📚 <b>بخش آموزشی</b>", reply_markup=information_menu())
    elif action == "calendar":
        await delete_panel(callback.message)
        await _open_calendar(callback.message, session, user, back_callback=back_callback)
    elif action in {"exams", "homework", "reports"}:
        await delete_panel(callback.message)
        await ask_class(
            callback.message,
            session,
            "today" if action == "reports" else action,
            user,
            back_callback=back_callback,
        )
    elif action == "announcements":
        from classmate.bot.handlers.phase1 import announcements

        await delete_panel(callback.message)
        await announcements(callback.message, session, back_callback=back_callback)
    await callback.answer()


@router.callback_query(F.data == "info:menu")
async def cb_information_menu(callback: CallbackQuery) -> None:
    if callback.message is None:
        return
    await delete_panel(callback.message)
    await callback.message.answer("📚 <b>بخش آموزشی</b>", reply_markup=information_menu())
    await callback.answer()


@router.callback_query(F.data.startswith("menu:"))
async def cb_menu(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None:
        return
    action = callback.data.split(":", 1)[1]
    if action == "education":
        await render_panel(callback.message, "📚 <b>بخش آموزشی</b>", information_menu())
    elif action in {"homework", "exams", "week", "today"}:
        await ask_class(
            callback.message,
            session,
            action,
            await get_user(session, callback.from_user, private=True),
            back_callback="ui:home",
        )
    else:
        await callback.answer("این گزینه دیگه در دسترس نیست.", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("pick:"))
async def cb_pick(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None:
        return
    parts = callback.data.split(":")
    _, action, id_s, *back_parts = parts
    back_callback = {
        "dashboard": "dashboard:today",
        "info_menu": "info:menu",
        "p1_dashboard": "p1:dashboard",
        "main_menu": "ui:home",
        "more_menu": "ui:more",
    }.get(back_parts[0] if back_parts else None)
    user = await get_user(session, callback.from_user, private=True)
    await delete_panel(callback.message)
    if action == "prefs":
        from classmate.bot.handlers.phase1 import _render_preferences

        class_id = int(id_s)
        context = await get_class_with_school(session, class_id)
        if context is None or not await user_can_access_class(session, user, class_id):
            await _result(callback.message, "دسترسی این کلاس برای حساب تو فعّال نیست.", back_callback)
        else:
            await _render_preferences(
                callback.message,
                session,
                user,
                class_id,
                context[0].name,
                back_callback=back_callback or "ui:home",
            )
    else:
        await run_view(
            callback.message,
            session,
            action,
            int(id_s),
            user,
            back_callback=back_callback,
        )
    await callback.answer()
