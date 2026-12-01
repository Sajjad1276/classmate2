"""Owner UI for database-managed class reminder events and delivery policy."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from html import escape
from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from classmate.bot.handlers.ui import get_user
from classmate.bot.keyboards import cancel_kb, main_menu
from classmate.bot.states import ReminderEventForm, ReminderIntervalForm, ReminderSendForm, ReminderTemplateForm
from classmate.core.enums import OutboxStatus
from classmate.db.models import (
    ClassReminderCampaign,
    ClassReminderEvent,
    ClassReminderSettings,
    TelegramOutbox,
    User,
)
from classmate.domain.dates import jalali_datetime
from classmate.services.owner_reminders import (
    EVENT_LABELS,
    current_reminder_body,
    eligible_targets,
    find_class104,
    format_jalali_date,
    get_or_create_settings,
    list_events,
    parse_jalali_date,
    queue_reminder_campaign,
)

router = Router(name="owner_reminders")
PAGE_SIZE = 5


def _menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 رویدادهای برنامه", callback_data="owner_reminders:events:0", style="primary")],
        [InlineKeyboardButton(text="➕ افزودن رویداد", callback_data="owner_reminders:add", style="success")],
        [InlineKeyboardButton(text="👁 پیش‌نمایش یادآوری", callback_data="owner_reminders:preview")],
        [InlineKeyboardButton(text="⚙️ تنظیمات ارسال خودکار", callback_data="owner_reminders:settings")],
        [InlineKeyboardButton(text="📤 ارسال فوری", callback_data="owner_reminders:send")],
        [InlineKeyboardButton(text="📊 تاریخچهٔ ارسال‌ها", callback_data="owner_reminders:history:0")],
        [InlineKeyboardButton(text="‹ امکانات بیشتر", callback_data="ui:more", style="danger")],
    ])


def _back_markup(callback_data: str = "owner_reminders:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="‹ بازگشت", callback_data=callback_data, style="danger")]
    ])


async def _owner(session: AsyncSession, telegram_user) -> User | None:
    try:
        user = await get_user(session, telegram_user, private=True)
    except PermissionError:
        return None
    return user if user.is_active and user.is_platform_admin else None


async def _edit_or_answer(target: Message, text: str, markup: InlineKeyboardMarkup) -> None:
    try:
        await target.edit_text(text, reply_markup=markup)
    except Exception:
        await target.answer(text, reply_markup=markup)


async def _private_owner_callback(
    callback: CallbackQuery, session: AsyncSession
) -> tuple[User | None, int | None]:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("این عملیات رو فقط از گفت‌وگوی خصوصی ربات انجام بده.", show_alert=True)
        return None, None
    owner = await _owner(session, callback.from_user)
    if owner is None:
        await callback.answer("این بخش فقط برای مالک سامانه فعاله.", show_alert=True)
        return None, None
    context = await find_class104(session)
    if context is None:
        await callback.answer("کلاس دهم ۱۰۴ به‌صورت یکتا و فعال پیدا نشد. تنظیمات کلاس رو بررسی کن.", show_alert=True)
        return owner, None
    return owner, context[0].id


async def _home_text(session: AsyncSession, class_id: int) -> str:
    settings = await get_or_create_settings(session, class_id)
    events = await list_events(session, class_id, active_only=True)
    now = datetime.now(timezone.utc)
    future_count = sum(1 for event in events if event.event_date > now.astimezone(ZoneInfo("Asia/Tehran")).date())
    next_send = (
        jalali_datetime(settings.next_send_at, "Asia/Tehran")
        if settings.next_send_at is not None
        else "تنظیم نشده"
    )
    last_send = (
        jalali_datetime(settings.last_enqueued_at, "Asia/Tehran")
        if settings.last_enqueued_at is not None
        else "هنوز ارسال خودکاری ثبت نشده"
    )
    state = "🟢 فعال" if settings.enabled else "⚪ متوقف"
    return (
        "🔔 <b>برنامه و یادآوری کلاس ۱۰۴</b>\n\n"
        f"ارسال خودکار: <b>{state}</b>\n"
        f"رویدادهای فعال: <b>{len(events)}</b>\n"
        f"رویدادهای آینده: <b>{future_count}</b>\n"
        f"فاصله ارسال: <b>{settings.interval_hours} ساعت</b>\n"
        f"آخرین ثبت در صف: <b>{last_send}</b>\n"
        f"نوبت بعدی: <b>{next_send}</b>\n\n"
        "رویدادها و زمان‌بندی یادآوری‌ها رو از همین پنل تنظیم کن.\n"
        "تغییرات ذخیره می‌شن و با راه‌اندازی دوباره ربات از بین نمی‌رن."
    )


@router.callback_query(F.data == "owner_reminders:home")
async def open_owner_reminders(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    await state.clear()
    text = await _home_text(session, class_id)
    await callback.answer()
    await _edit_or_answer(callback.message, text, _menu_markup())


@router.callback_query(F.data.regexp(r"^owner_reminders:events:[0-9]+$"))
async def show_events(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    await state.clear()
    page = int((callback.data or "").split(":")[-1])
    events = await list_events(session, class_id, active_only=False)
    total_pages = max(1, (len(events) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), total_pages - 1)
    visible = events[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    lines = ["📅 <b>رویدادهای برنامه کلاس ۱۰۴</b>", f"صفحهٔ {page + 1} از {total_pages}", ""]
    buttons = []
    for event in visible:
        status = "فعال" if event.is_active else "غیرفعال"
        label = EVENT_LABELS.get(event.event_type, EVENT_LABELS["other"])
        lines.append(
            f"• <b>{escape(event.title)}</b> — {label}\n"
            f"  تاریخ: {format_jalali_date(event.event_date)} | {status}"
        )
        buttons.append([
            InlineKeyboardButton(text=f"✏️ ویرایش · {event.title[:24]}", callback_data=f"owner_reminders:edit:{event.id}"),
            InlineKeyboardButton(text="🗑 حذف", callback_data=f"owner_reminders:delete:{event.id}", style="danger"),
        ])
    if not visible:
        lines.append("هنوز رویدادی ثبت نکردی.")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="‹ قبلی", callback_data=f"owner_reminders:events:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="بعدی ›", callback_data=f"owner_reminders:events:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.extend([
        [InlineKeyboardButton(text="➕ افزودن رویداد", callback_data="owner_reminders:add", style="success")],
        [InlineKeyboardButton(text="‹ بازگشت", callback_data="owner_reminders:home", style="danger")],
    ])
    await callback.answer()
    await _edit_or_answer(callback.message, "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data == "owner_reminders:add")
async def add_event_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    await state.clear()
    await state.update_data(mode="create", class_id=class_id)
    await callback.answer()
    await callback.message.answer(
        "نوع رویداد رو انتخاب کن:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📚 تدریس", callback_data="owner_reminders:type:lesson")],
            [InlineKeyboardButton(text="📝 امتحان", callback_data="owner_reminders:type:exam")],
            [InlineKeyboardButton(text="✏️ تکلیف", callback_data="owner_reminders:type:homework")],
            [InlineKeyboardButton(text="📣 اطلاعیه", callback_data="owner_reminders:type:notice")],
            [InlineKeyboardButton(text="📌 سایر موارد", callback_data="owner_reminders:type:other")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="owner_reminders:home", style="danger")],
        ]),
    )


@router.callback_query(F.data.regexp(r"^owner_reminders:type:(lesson|exam|homework|notice|other)$"))
async def choose_event_type(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        await state.clear()
        return
    data = await state.get_data()
    if data.get("class_id") != class_id:
        await state.clear()
        await callback.answer("این فرم منقضی شده. دوباره از اول شروع کن.", show_alert=True)
        return
    event_type = (callback.data or "").split(":")[-1]
    await state.update_data(event_type=event_type)
    await state.set_state(ReminderEventForm.title)
    await callback.answer()
    await callback.message.answer("عنوان رویداد یا نام درس رو بفرست:", reply_markup=cancel_kb())


@router.callback_query(F.data.regexp(r"^owner_reminders:edit:[0-9]+$"))
async def edit_event_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    event_id = int((callback.data or "").split(":")[-1])
    event = await session.get(ClassReminderEvent, event_id)
    if event is None or event.class_id != class_id:
        await callback.answer("این رویداد پیدا نشد یا دیگه در دسترس نیست.", show_alert=True)
        return
    await state.clear()
    await state.update_data(mode="edit", class_id=class_id, event_id=event_id, event_type=event.event_type)
    await callback.answer()
    await callback.message.answer(
        f"✏️ <b>ویرایش رویداد: {escape(event.title)}</b>\nنوع جدید رویداد رو انتخاب کن:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📚 تدریس", callback_data="owner_reminders:type:lesson")],
            [InlineKeyboardButton(text="📝 امتحان", callback_data="owner_reminders:type:exam")],
            [InlineKeyboardButton(text="✏️ تکلیف", callback_data="owner_reminders:type:homework")],
            [InlineKeyboardButton(text="📣 اطلاعیه", callback_data="owner_reminders:type:notice")],
            [InlineKeyboardButton(text="📌 سایر موارد", callback_data="owner_reminders:type:other")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="owner_reminders:home", style="danger")],
        ]),
    )


@router.message(ReminderEventForm.title, F.text, ~F.text.in_({"❌ انصراف"}), ~CommandStart())
async def event_title_received(message: Message, state: FSMContext) -> None:
    title = (message.text or "").strip()
    if not title or len(title) > 180:
        await message.answer("عنوان باید بین ۱ تا ۱۸۰ کاراکتر باشه. دوباره بفرست.")
        return
    await state.update_data(title=title)
    await state.set_state(ReminderEventForm.event_date)
    await message.answer(
        "تاریخ رویداد رو به شمسی بفرست؛ مثلاً ۱۴۰۵/۰۹/۱۱.",
        reply_markup=cancel_kb(),
    )


@router.message(ReminderEventForm.event_date, F.text, ~F.text.in_({"❌ انصراف"}), ~CommandStart())
async def event_date_received(message: Message, state: FSMContext) -> None:
    try:
        event_date = parse_jalali_date(message.text or "")
    except ValueError as exc:
        await message.answer(f"⚠️ {escape(str(exc))}\nتاریخ رو دوباره وارد کن.")
        return
    if event_date <= datetime.now(ZoneInfo("Asia/Tehran")).date():
        await message.answer("تاریخ رویداد باید بعد از امروز باشه؛ یادآوری‌ها فقط برای روزهای آینده ارسال می‌شن.")
        return
    await state.update_data(event_date=event_date.isoformat())
    await state.set_state(ReminderEventForm.details)
    await message.answer(
        "توضیحات رویداد رو بفرست. اگه توضیحی نداره، فقط یک خط تیره «-» بفرست.",
        reply_markup=cancel_kb(),
    )


@router.message(ReminderEventForm.details, F.text, ~F.text.in_({"❌ انصراف"}), ~CommandStart())
async def event_details_received(message: Message, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    owner = await _owner(session, message.from_user)
    if owner is None:
        await state.clear()
        await message.answer("این بخش فقط برای مالک سامانه فعاله.")
        return
    details = (message.text or "").strip()
    if details == "-":
        details = ""
    if len(details) > 1500:
        await message.answer("توضیحات بیشتر از ۱۵۰۰ کاراکتره. کوتاه‌ترش کن.")
        return
    class_id = int(data["class_id"])
    event_date = datetime.fromisoformat(data["event_date"]).date()
    if data.get("mode") == "edit":
        event = await session.get(ClassReminderEvent, int(data["event_id"]))
        if event is None or event.class_id != class_id:
            await state.clear()
            await message.answer("رویداد پیدا نشد؛ عملیات لغو شد.")
            return
        event.event_type = data["event_type"]
        event.title = data["title"]
        event.event_date = event_date
        event.is_active = True
        event.details = details
        event.updated_by = owner.id
        action = "به‌روزرسانی شد"
    else:
        session.add(ClassReminderEvent(
            class_id=class_id,
            event_type=data["event_type"],
            title=data["title"],
            event_date=event_date,
            details=details,
            is_active=True,
            created_by=owner.id,
            updated_by=owner.id,
        ))
        action = "ثبت شد"
    settings = await get_or_create_settings(session, class_id, actor_id=owner.id)
    settings.updated_by = owner.id
    await session.flush()
    await state.clear()
    await message.answer(
        f"✅ رویداد «{escape(data['title'])}» {action}.\n"
        "تاریخ و توضیحات ذخیره شدن.",
        reply_markup=main_menu(is_owner=True),
    )


@router.callback_query(F.data.regexp(r"^owner_reminders:delete:[0-9]+$"))
async def delete_event_preview(callback: CallbackQuery, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    event_id = int((callback.data or "").split(":")[-1])
    event = await session.get(ClassReminderEvent, event_id)
    if event is None or event.class_id != class_id:
        await callback.answer("این رویداد پیدا نشد یا دیگه در دسترس نیست.", show_alert=True)
        return
    await callback.answer()
    await callback.message.edit_text(
        f"⚠️ رویداد «{escape(event.title)}» با تاریخ {format_jalali_date(event.event_date)} غیرفعال بشه؟",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید غیرفعال‌سازی", callback_data=f"owner_reminders:delete_confirm:{event_id}", style="danger")],
            [InlineKeyboardButton(text="انصراف", callback_data=f"owner_reminders:events:0")],
        ]),
    )


@router.callback_query(F.data.regexp(r"^owner_reminders:delete_confirm:[0-9]+$"))
async def delete_event_confirm(callback: CallbackQuery, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    event_id = int((callback.data or "").split(":")[-1])
    event = await session.get(ClassReminderEvent, event_id)
    if event is None or event.class_id != class_id:
        await callback.answer("این رویداد پیدا نشد یا دیگه در دسترس نیست.", show_alert=True)
        return
    event.is_active = False
    event.updated_by = owner.id
    settings = await get_or_create_settings(session, class_id, actor_id=owner.id)
    settings.updated_by = owner.id
    await callback.answer("رویداد غیرفعال شد.")
    await _edit_or_answer(callback.message, "✅ رویداد غیرفعال شد و دیگه در یادآوری‌های بعدی نمایش داده نمی‌شه.", _back_markup("owner_reminders:events:0"))


@router.callback_query(F.data == "owner_reminders:preview")
async def preview_reminder(callback: CallbackQuery, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    body = await current_reminder_body(session, class_id)
    targets = await eligible_targets(
        session,
        (await find_class104(session))[0],
        to_group=True,
        to_private=True,
    )
    group_target = any(target["target_type"] == "group" for target in targets)
    private_count = sum(1 for target in targets if target["target_type"] == "private")
    if body and len(body) > 4096:
        await callback.answer("متن یادآوری از محدودیت تلگرام طولانی‌تره. رویدادها یا قالب رو کوتاه‌تر کن.", show_alert=True)
        return
    if not body:
        body = "برای روزهای آینده رویداد فعالی ثبت نشده."
    text = (
        "👁 <b>پیش‌نمایش یادآوری</b>\n\n"
        f"{body}\n\n"
        f"گروه کلاس: {'وصل' if group_target else 'وصل نیست'}\n"
        f"اعضای خصوصی واجد شرایط: {private_count}"
    )
    await callback.answer()
    await _edit_or_answer(callback.message, text, _back_markup())


@router.callback_query(F.data == "owner_reminders:settings")
async def reminder_settings(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext | None = None,
    *,
    answer: bool = True,
) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    if state is not None:
        await state.clear()
    settings = await get_or_create_settings(session, class_id, actor_id=owner.id)
    text = (
        "⚙️ <b>تنظیمات ارسال خودکار</b>\n\n"
        f"وضعیت: {'فعال' if settings.enabled else 'متوقف'}\n"
        f"فاصلهٔ ارسال: {settings.interval_hours} ساعت\n"
        f"گروه کلاس: {'فعال' if settings.send_to_group else 'غیرفعال'}\n"
        f"پیام خصوصی: {'فعال' if settings.send_to_private else 'غیرفعال'}\n\n"
        "قالب پیام رو هم از همین پنل می‌تونی تغییر بدی.\n"
        "تنظیمات ذخیره می‌شن و با راه‌اندازی دوباره ربات، زمان‌بندی از اول شروع نمی‌شه."
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏸ توقف ارسال خودکار" if settings.enabled else "▶️ فعال‌سازی ارسال خودکار", callback_data="owner_reminders:toggle:enabled")],
        [InlineKeyboardButton(text="تغییر فاصله ارسال", callback_data="owner_reminders:interval")],
        [InlineKeyboardButton(text="✍️ ویرایش متن یادآوری", callback_data="owner_reminders:template")],
        [InlineKeyboardButton(text=f"{'✅' if settings.send_to_group else '⬜'} گروه کلاس", callback_data="owner_reminders:toggle:group")],
        [InlineKeyboardButton(text=f"{'✅' if settings.send_to_private else '⬜'} کاربران خصوصی", callback_data="owner_reminders:toggle:private")],
        [InlineKeyboardButton(text="‹ بازگشت", callback_data="owner_reminders:home", style="danger")],
    ])
    if answer:
        await callback.answer()
    await _edit_or_answer(callback.message, text, markup)


@router.callback_query(F.data.regexp(r"^owner_reminders:toggle:(enabled|group|private)$"))
async def toggle_reminder_setting(callback: CallbackQuery, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    settings = await get_or_create_settings(session, class_id, actor_id=owner.id)
    option = (callback.data or "").split(":")[-1]
    if option == "enabled":
        if not settings.enabled:
            body = await current_reminder_body(session, class_id)
            if not body:
                await callback.answer("اول حداقل یک رویداد برای آینده ثبت کن.", show_alert=True)
                await reminder_settings(callback, session, answer=False)
                return
            if len(body) > 4096:
                await callback.answer("متن یادآوری از محدودیت تلگرام طولانی‌تره. رویدادها یا قالب رو کوتاه‌تر کن.", show_alert=True)
                await reminder_settings(callback, session, answer=False)
                return
            context = await find_class104(session)
            targets = (
                await eligible_targets(
                    session,
                    context[0],
                    to_group=settings.send_to_group,
                    to_private=settings.send_to_private,
                )
                if context is not None
                else []
            )
            if not targets:
                await callback.answer("مقصدی برای ارسال آماده نیست. اتصال گروه یا کاربران خصوصی رو بررسی کن.", show_alert=True)
                await reminder_settings(callback, session, answer=False)
                return
            settings.enabled = True
            settings.next_send_at = datetime.now(timezone.utc) + timedelta(hours=settings.interval_hours)
        else:
            settings.enabled = False
            settings.next_send_at = None
    elif option == "group":
        settings.send_to_group = not settings.send_to_group
    else:
        settings.send_to_private = not settings.send_to_private
    settings.updated_by = owner.id
    if not settings.send_to_group and not settings.send_to_private:
        settings.enabled = False
        settings.next_send_at = None
        await callback.answer("حداقل یک مقصد باید فعال باشه؛ ارسال خودکار متوقف شد.", show_alert=True)
    else:
        await callback.answer("تنظیمات ذخیره شد. ✅")
    await reminder_settings(callback, session, answer=False)




@router.callback_query(F.data == "owner_reminders:template")
async def reminder_template_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    settings = await get_or_create_settings(session, class_id, actor_id=owner.id)
    await state.clear()
    await state.update_data(class_id=class_id)
    await state.set_state(ReminderTemplateForm.template)
    await callback.answer()
    await callback.message.answer(
        "✍️ <b>ویرایش متن یادآوری</b>\n\n"
        "متن فعلی پایین‌تر نمایش داده شده. متن جدید رو در یک پیام بفرست.\n"
        "متغیر <code>{events}</code> الزامیه؛ <code>{class_name}</code> و "
        "<code>{current_date}</code> اختیاری هستن.\n"
        "رویدادها در محل متغیر <code>{events}</code> قرار می‌گیرن.\n\n"
        f"<pre>{escape(settings.message_template)}</pre>",
        reply_markup=cancel_kb(),
    )


@router.message(ReminderTemplateForm.template, F.text, ~F.text.in_({"❌ انصراف"}), ~CommandStart())
async def reminder_template_received(message: Message, state: FSMContext, session: AsyncSession) -> None:
    owner = await _owner(session, message.from_user)
    if owner is None:
        await state.clear()
        await message.answer("این بخش فقط برای مالک سامانه فعاله.")
        return
    template = (message.text or "").strip()
    if "{events}" not in template:
        await message.answer("قالب باید متغیر {events} رو داشته باشه. اضافه‌اش کن و دوباره بفرست.")
        return
    if len(template) > 3000:
        await message.answer("قالب نباید بیشتر از ۳۰۰۰ کاراکتر باشه.")
        return
    data = await state.get_data()
    settings = await get_or_create_settings(session, int(data["class_id"]), actor_id=owner.id)
    settings.message_template = template
    settings.updated_by = owner.id
    await session.flush()
    await state.clear()
    await message.answer(
        "✅ متن یادآوری ذخیره شد. از این به بعد پیش‌نمایش و ارسال‌ها از همین متن استفاده می‌کنن.",
        reply_markup=main_menu(is_owner=True),
    )


@router.callback_query(F.data == "owner_reminders:interval")
async def reminder_interval_start(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    await state.clear()
    await state.update_data(class_id=class_id)
    await state.set_state(ReminderIntervalForm.hours)
    await callback.answer()
    await callback.message.answer("فاصله ارسال رو به ساعت وارد کن؛ عددی بین ۱ تا ۱۶۸.", reply_markup=cancel_kb())


@router.message(ReminderIntervalForm.hours, F.text, ~F.text.in_({"❌ انصراف"}), ~CommandStart())
async def reminder_interval_received(message: Message, state: FSMContext, session: AsyncSession) -> None:
    try:
        raw_hours = (message.text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        hours = int(raw_hours)
    except ValueError:
        await message.answer("فقط عدد صحیح بین ۱ تا ۱۶۸ وارد کن.")
        return
    if not 1 <= hours <= 168:
        await message.answer("فاصله باید بین ۱ تا ۱۶۸ ساعت باشه.")
        return
    data = await state.get_data()
    owner = await _owner(session, message.from_user)
    if owner is None:
        await state.clear()
        await message.answer("این بخش فقط برای مالک سامانه فعاله.")
        return
    settings = await get_or_create_settings(session, int(data["class_id"]), actor_id=owner.id)
    settings.interval_hours = hours
    settings.updated_by = owner.id
    settings.next_send_at = (
        datetime.now(timezone.utc) + timedelta(hours=hours)
        if settings.enabled else None
    )
    await state.clear()
    await message.answer(f"✅ فاصله ارسال خودکار روی {hours} ساعت تنظیم شد.", reply_markup=main_menu(is_owner=True))


@router.callback_query(F.data == "owner_reminders:send")
async def choose_manual_send(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    body = await current_reminder_body(session, class_id)
    if not body:
        await callback.answer("رویداد آینده‌ای برای ارسال ثبت نشده.", show_alert=True)
        return
    if len(body) > 4096:
        await callback.answer("متن یادآوری از محدودیت تلگرام طولانی‌تره؛ رویدادها یا قالب رو کوتاه‌تر کن.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await _edit_or_answer(
        callback.message,
        "📤 <b>ارسال فوری یادآوری</b>\n\nمشخص کن پیام به کجا ارسال بشه:",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="گروه و گفت‌وگوهای خصوصی", callback_data="owner_reminders:sendto:both")],
            [InlineKeyboardButton(text="فقط گروه کلاس", callback_data="owner_reminders:sendto:group")],
            [InlineKeyboardButton(text="فقط گفت‌وگوهای خصوصی", callback_data="owner_reminders:sendto:private")],
            [InlineKeyboardButton(text="‹ بازگشت", callback_data="owner_reminders:home", style="danger")],
        ]),
    )


@router.callback_query(F.data.regexp(r"^owner_reminders:sendto:(both|group|private)$"))
async def manual_send_preview(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    dest = (callback.data or "").split(":")[-1]
    context = await find_class104(session)
    if context is None:
        await callback.answer("کلاس فعالی پیدا نشد.", show_alert=True)
        return
    body = await current_reminder_body(session, class_id)
    if not body:
        await callback.answer("رویداد آینده‌ای برای ارسال وجود ندارد.", show_alert=True)
        return
    if len(body) > 4096:
        await callback.answer("متن یادآوری از محدودیت تلگرام طولانی‌تره. قالب یا رویدادها رو کوتاه‌تر کن.", show_alert=True)
        return
    targets = await eligible_targets(
        session,
        context[0],
        to_group=dest in {"both", "group"},
        to_private=dest in {"both", "private"},
    )
    if not targets:
        await callback.answer("برای این مقصد مخاطب فعالی پیدا نشد.", show_alert=True)
        return
    await state.clear()
    await state.update_data(class_id=class_id, destination=dest, campaign_id=uuid4().hex)
    await state.set_state(ReminderSendForm.confirm)
    await callback.answer()
    await _edit_or_answer(
        callback.message,
        "🔍 <b>پیش‌نمایش ارسال فوری</b>\n\n"
        f"{body}\n\n"
        f"مخاطبان واجد شرایط: <b>{len(targets)}</b>\n"
        "این ارسال جدا از زمان‌بندی خودکاره و زمان ارسال بعدی رو تغییر نمی‌ده.\n\n"
        "برای ادامه، ارسال رو تأیید کن.",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید و ارسال", callback_data="owner_reminders:send_confirm", style="success")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="owner_reminders:home", style="danger")],
        ]),
    )


@router.callback_query(F.data == "owner_reminders:send_confirm")
async def manual_send_confirm(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        await state.clear()
        return
    data = await state.get_data()
    if (
        data.get("class_id") != class_id
        or data.get("destination") not in {"both", "group", "private"}
        or not isinstance(data.get("campaign_id"), str)
        or len(data["campaign_id"]) != 32
    ):
        await state.clear()
        await callback.answer("این پیش‌نمایش منقضی شده. دوباره شروع کن.", show_alert=True)
        return
    context = await find_class104(session)
    body = await current_reminder_body(session, class_id)
    if context is None or not body or len(body) > 4096:
        await state.clear()
        await callback.answer("اطلاعات برنامه یا کلاس معتبر نیست.", show_alert=True)
        return
    dest = data["destination"]
    targets = await eligible_targets(
        session,
        context[0],
        to_group=dest in {"both", "group"},
        to_private=dest in {"both", "private"},
    )
    if not targets:
        await callback.answer("در حال حاضر مقصدی برای ارسال وجود نداره.", show_alert=True)
        return
    campaign_id, queued = await queue_reminder_campaign(
        session,
        class_group=context[0],
        content=body,
        targets=targets,
        kind="manual",
        actor_id=owner.id,
        dedupe_key=f"manual:{class_id}:{data['campaign_id']}",
        campaign_id=str(data["campaign_id"]),
    )
    await state.clear()
    await callback.answer("درخواست ارسال در صف قرار گرفت.")
    await _edit_or_answer(
        callback.message,
        "✅ <b>درخواست ارسال فوری ثبت شد</b>\n\n"
        f"شناسهٔ کمپین: <code>{campaign_id}</code>\n"
        f"پیام‌های در صف: <b>{queued}</b>\n"
        "بعد از پردازش صف، نتیجه ارسال رو در تاریخچه می‌بینی.",
        _back_markup(),
    )


@router.callback_query(F.data.regexp(r"^owner_reminders:history:[0-9]+$"))
async def reminder_history(callback: CallbackQuery, session: AsyncSession) -> None:
    owner, class_id = await _private_owner_callback(callback, session)
    if owner is None or class_id is None:
        return
    page = int((callback.data or "").split(":")[-1])
    campaigns = list((await session.scalars(
        select(ClassReminderCampaign)
        .where(ClassReminderCampaign.class_id == class_id)
        .order_by(ClassReminderCampaign.created_at.desc())
        .offset(page * PAGE_SIZE)
        .limit(PAGE_SIZE + 1)
    )).all())
    has_next = len(campaigns) > PAGE_SIZE
    campaigns = campaigns[:PAGE_SIZE]
    lines = ["📊 <b>تاریخچه ارسال یادآوری‌ها</b>", ""]
    buttons = []
    for item in campaigns:
        prefix = f"class-reminder:{item.id}:%"
        sent = await session.scalar(select(func.count(TelegramOutbox.id)).where(
            TelegramOutbox.idempotency_key.like(prefix), TelegramOutbox.status == OutboxStatus.SENT
        )) or 0
        pending = await session.scalar(select(func.count(TelegramOutbox.id)).where(
            TelegramOutbox.idempotency_key.like(prefix),
            TelegramOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING, OutboxStatus.RETRY])
        )) or 0
        failed = await session.scalar(select(func.count(TelegramOutbox.id)).where(
            TelegramOutbox.idempotency_key.like(prefix), TelegramOutbox.status == OutboxStatus.FAILED
        )) or 0
        cancelled = await session.scalar(select(func.count(TelegramOutbox.id)).where(
            TelegramOutbox.idempotency_key.like(prefix), TelegramOutbox.status == OutboxStatus.CANCELLED
        )) or 0
        created = jalali_datetime(item.created_at, "Asia/Tehran")
        kind = "دستی" if item.kind == "manual" else "خودکار"
        lines.append(
            f"• <b>{kind}</b> | {created}\n"
            f"  صف: {item.queued_count}/{item.recipient_count} | موفق: {sent} | در انتظار: {pending} | ناموفق: {failed} | لغوشده: {cancelled}"
        )
    if not campaigns:
        lines.append("هنوز ارسالی ثبت نشده.")
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="‹ قبلی", callback_data=f"owner_reminders:history:{page - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton(text="بعدی ›", callback_data=f"owner_reminders:history:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="‹ بازگشت", callback_data="owner_reminders:home", style="danger")])
    await callback.answer()
    await _edit_or_answer(callback.message, "\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons))


@router.message(ReminderEventForm.title, F.text == "❌ انصراف")
@router.message(ReminderEventForm.event_date, F.text == "❌ انصراف")
@router.message(ReminderEventForm.details, F.text == "❌ انصراف")
@router.message(ReminderIntervalForm.hours, F.text == "❌ انصراف")
@router.message(ReminderTemplateForm.template, F.text == "❌ انصراف")
async def cancel_reminder_wizard(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    owner = await _owner(session, message.from_user)
    await message.answer(
        "عملیات مدیریت یادآوری لغو شد.",
        reply_markup=main_menu(is_owner=owner is not None),
    )
