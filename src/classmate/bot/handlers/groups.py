"""Panel-driven, permission-checked Telegram group linking."""

import logging
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    ChatAdministratorRights,
    KeyboardButton,
    KeyboardButtonRequestChat,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy.ext.asyncio import AsyncSession

from classmate.bot.handlers.ui import get_user, menu_for
from classmate.bot.states import GroupLinkForm
from classmate.services.permissions import (
    connect_group_by_code,
    hash_code,
    make_code,
    get_class_with_school,
    is_class_manager,
    issue_class_group_link_code,
)

router = Router(name="group-link")
logger = logging.getLogger(__name__)
LINE_BREAK = chr(10)


def _requested_group_admin_rights() -> ChatAdministratorRights:
    return ChatAdministratorRights(
        is_anonymous=False,
        can_manage_chat=True,
        can_delete_messages=False,
        can_manage_video_chats=False,
        can_restrict_members=False,
        can_promote_members=False,
        can_change_info=False,
        can_invite_users=False,
        can_post_stories=False,
        can_edit_stories=False,
        can_delete_stories=False,
        can_send_welcome_messages=False,
    )


def _cancel_group_link_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ لغو اتصال",
                    callback_data="group:link:cancel",
                    style="danger",
                )
            ]
        ]
    )


def _group_origin(parts: list[str]) -> tuple[str, int, str]:
    if len(parts) > 3 and parts[3] == "owner":
        return "owner", 0, ":owner"
    if len(parts) > 4 and parts[3] == "classes":
        try:
            page = max(0, int(parts[4]))
        except ValueError:
            page = 0
        suffix = f":classes:{page}" if page else ""
        return "classes", page, suffix
    return "classes", 0, ""


async def _build_group_management_panel(
    bot: Bot,
    session: AsyncSession,
    class_id: int,
    origin: str,
    page: int,
    origin_suffix: str,
) -> tuple[str, InlineKeyboardMarkup] | None:
    """Build the single inline panel used before and after the group-picker flow."""
    context = await get_class_with_school(session, class_id)
    if context is None:
        return None

    class_group, _, school = context
    if class_group.group_chat_id is None:
        connection_status = "⚪️ <b>هنوز وصل نشده</b>"
        group_details = "هنوز گروهی به این کلاس وصل نشده."
        action_text = "➕ وصل کردن گروه"
        status_button = []
    else:
        group_details = (
            f"گروه: <b>{escape(class_group.group_chat_title or 'بدون عنوان')}</b>\n"
            f"شناسه گروه: <code>{class_group.group_chat_id}</code>"
        )
        try:
            bot_user = await bot.get_me()
            bot_member = await bot.get_chat_member(
                chat_id=class_group.group_chat_id,
                user_id=bot_user.id,
            )
            if bot_member.status in {"administrator", "creator"}:
                connection_status = "✅ <b>فعاله</b> — ربات دسترسی مدیر داره."
            elif bot_member.status in {"member", "restricted"}:
                connection_status = "⚠️ <b>نیاز به دسترسی</b> — ربات عضو گروهه، اما مدیر نیست."
            else:
                connection_status = "🔴 <b>قطع شده</b> — ربات دیگه عضو گروه نیست."
        except TelegramAPIError:
            connection_status = "⚠️ <b>نامشخص</b> — تلگرام اجازه بررسی وضعیت اتصال رو نمی‌ده."
            logger.exception(
                "Could not inspect linked Telegram group",
                extra={"class_id": class_id, "chat_id": class_group.group_chat_id},
            )
        action_text = "🔄 تغییر گروه کلاس"
        status_button = [[
            InlineKeyboardButton(
                text="🔄 بررسی دوباره اتصال",
                callback_data=f"group:manage:{class_id}{origin_suffix}",
            )
        ]]

    body = (
        f"🛠 <b>گروه کلاس {escape(class_group.name)}</b>\n"
        f"🏫 مدرسه: {escape(school.name)}\n"
        f"🎓 پایه: {escape(class_group.grade)}\n\n"
        f"وضعیت اتصال: {connection_status}\n"
        f"{group_details}\n\n"
        "از این بخش می‌تونی گروه کلاس رو وصل یا جایگزین کنی و وضعیت دسترسی ربات رو بررسی کنی."
    )
    back_callback = (
        f"owner:class:{class_id}"
        if origin == "owner"
        else (f"ui:classes:{page}" if page else "ui:classes")
    )
    back_text = "‹ مشخصات کلاس" if origin == "owner" else "‹ فهرست کلاس‌ها"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=action_text,
            callback_data=f"group:select:{class_id}{origin_suffix}",
            style="success",
        )],
        *status_button,
        [InlineKeyboardButton(
            text="📖 راهنمای مدیریت گروه",
            callback_data=f"group:help:{class_id}{origin_suffix}",
        )],
        [InlineKeyboardButton(
            text=back_text,
            callback_data=back_callback,
            style="danger",
        )],
    ])
    return body, markup


async def _return_to_group_management(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    *,
    class_id: int | None,
    origin: str,
    page: int,
    notice: str,
) -> None:
    """Close the reply keyboard, show the result, then restore the previous inline menu."""
    await state.clear()
    await message.answer(notice, reply_markup=ReplyKeyboardRemove())

    if message.from_user is None:
        return
    actor = await get_user(session, message.from_user, private=True)
    if class_id and await is_class_manager(session, actor, class_id):
        origin_suffix = ":owner" if origin == "owner" else (f":classes:{page}" if page else "")
        view = await _build_group_management_panel(
            message.bot, session, class_id, origin, page, origin_suffix
        )
        if view is not None:
            await message.answer(view[0], reply_markup=view[1])
            return

    await message.answer(
        "🏠 <b>منوی اصلی</b>",
        reply_markup=await menu_for(session, actor),
    )


@router.callback_query(F.data.regexp(r"^group:manage:[0-9]+(?::owner|:classes:[0-9]+)?$"))
async def group_manage_panel(
    callback: CallbackQuery,
    session: AsyncSession,
) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("مدیریت گروه رو فقط از گفت‌وگوی خصوصی ربات انجام بده.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    class_id = int(parts[2])
    origin, page, origin_suffix = _group_origin(parts)
    actor = await get_user(session, callback.from_user, private=True)
    if not await is_class_manager(session, actor, class_id):
        await callback.answer("فقط مدیر کلاس یا مدیر مدرسه می‌تونه این بخش رو باز کنه.", show_alert=True)
        return

    view = await _build_group_management_panel(
        callback.bot, session, class_id, origin, page, origin_suffix
    )
    if view is None:
        await callback.answer("کلاس یا مدرسه فعال پیدا نشد.", show_alert=True)
        return

    await callback.answer()
    await callback.message.edit_text(view[0], reply_markup=view[1])


@router.callback_query(F.data.regexp(r"^group:help:[0-9]+(?::owner|:classes:[0-9]+)?$"))
async def group_management_help(callback: CallbackQuery, session: AsyncSession) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("راهنمای مدیریت گروه رو فقط از گفت‌وگوی خصوصی ربات باز کن.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    class_id = int(parts[2])
    _origin, _page, origin_suffix = _group_origin(["group", "manage", *parts[2:]])
    actor = await get_user(session, callback.from_user, private=True)
    if not await is_class_manager(session, actor, class_id):
        await callback.answer("دسترسی مدیریت این کلاس برای حساب تو فعّال نیست.", show_alert=True)
        return

    await callback.message.edit_text(
        "📖 <b>راهنمای اتصال گروه</b>\n\n"
        "۱. ربات ClassMate رو به گروه اضافه کن و دسترسی مدیر بهش بده.\n"
        "۲. از همین صفحه «وصل کردن گروه» رو انتخاب کن.\n"
        "۳. گروه موردنظر رو از انتخاب‌گر تلگرام انتخاب کن؛ باید مدیر همون گروه باشی.\n"
        "۴. بعد از انتخاب، ربات دسترسی‌ها رو بررسی می‌کنه و گروه رو به کلاس وصل می‌کنه.\n\n"
        "برای تغییر گروه هم همین مراحل رو انجام بده. گروه قبلی تا وقتی گروه جدید با موفقیت وصل نشه، فعال می‌مونه.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="📂 شروع اتصال گروه",
                        callback_data=f"group:select:{class_id}{origin_suffix}",
                        style="success",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="‹ بازگشت به مدیریت گروه",
                        callback_data=f"group:manage:{class_id}{origin_suffix}",
                        style="danger",
                    )
                ],
            ]
        ),
    )
    await callback.answer()

@router.callback_query(F.data == "group:link:start")
async def group_link_start(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    if callback.message is None or callback.message.chat.type not in {"group", "supergroup"}:
        await callback.answer("این دکمه رو باید داخل خود گروه تلگرام بزنی.", show_alert=True)
        return
    await state.clear()
    await state.set_state(GroupLinkForm.code)
    await callback.answer()
    await callback.message.answer(
        "کد یک‌بارمصرف اتصال کلاس رو بفرست.\n"
        "فقط مدیر یا مالک همین گروه می‌تونه این کار رو انجام بده.",
        reply_markup=_cancel_group_link_keyboard(),
    )


@router.callback_query(F.data == "group:link:cancel")
async def group_link_cancel(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    await state.clear()
    await callback.answer("اتصال گروه لغو شد.")
    if callback.message is not None:
        await callback.message.edit_reply_markup(reply_markup=None)


@router.message(GroupLinkForm.code, F.text, ~CommandStart())
async def link_group_code_input(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    if message.chat.type not in {"group", "supergroup"} or message.from_user is None:
        await state.clear()
        await message.answer("اتصال گروه رو فقط داخل خود گروه تلگرام انجام بده.")
        return

    code = (message.text or "").strip().upper()
    if not 16 <= len(code) <= 64 or any(ch.isspace() for ch in code):
        await message.answer(
            "کد اتصال معتبر نیست. بدون فاصله دوباره بفرستش.",
            reply_markup=_cancel_group_link_keyboard(),
        )
        return

    try:
        bot_user = await message.bot.get_me()
        bot_member = await message.bot.get_chat_member(
            chat_id=message.chat.id,
            user_id=bot_user.id,
        )
        actor_member = await message.bot.get_chat_member(
            chat_id=message.chat.id,
            user_id=message.from_user.id,
        )
    except TelegramAPIError:
        await message.answer(
            "برای اتصال، اول ربات ClassMate رو در گروه مدیر کن و دوباره تلاش کن.",
            reply_markup=_cancel_group_link_keyboard(),
        )
        return

    actor = await get_user(session, message.from_user, private=False)
    try:
        async with session.begin_nested():
            linked_class = await connect_group_by_code(
                session,
                code=code,
                chat_id=message.chat.id,
                chat_title=message.chat.title or str(message.chat.id),
                actor=actor,
                bot_is_admin=bot_member.status in {"administrator", "creator"},
                actor_is_admin=actor_member.status in {"administrator", "creator"},
            )
    except (PermissionError, ValueError) as exc:
        await message.answer(
            f"{exc}\n\nکد رو دوباره بفرست یا اتصال رو لغو کن.",
            reply_markup=_cancel_group_link_keyboard(),
        )
        return

    await state.clear()
    await message.answer(
        "✅ گروه با موفقیت به کلاس وصل شد.\n"
        f"کلاس: <b>{linked_class.name}</b>\n"
        "گروه قبلی در صورت وجود جایگزین شد. کد یک‌بارمصرف هم دیگه قابل استفاده نیست."
    )


@router.callback_query(F.data.regexp(r"^group:select:[0-9]+(?::owner|:classes:[0-9]+)?$"))
async def select_group_for_class(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    if callback.message is None or callback.message.chat.type != "private":
        await callback.answer("انتخاب گروه رو فقط از پنل خصوصی ربات انجام بده.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    class_id = int(parts[2])
    origin, page, _origin_suffix = _group_origin(["group", "manage", *parts[2:]])
    actor = await get_user(session, callback.from_user, private=True)
    if not await is_class_manager(session, actor, class_id):
        await callback.answer("دسترسی مدیریت این کلاس برای حساب تو فعّال نیست.", show_alert=True)
        return

    await state.clear()
    await state.set_state(GroupLinkForm.selecting)
    await state.update_data(group_class_id=class_id, group_origin=origin, group_page=page)
    picker = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="📂 انتخاب گروه تلگرام",
                    request_chat=KeyboardButtonRequestChat(
                        request_id=class_id,
                        chat_is_channel=False,
                        user_administrator_rights=_requested_group_admin_rights(),
                        bot_administrator_rights=_requested_group_admin_rights(),
                        bot_is_member=True,
                    ),
                )
            ],
            [KeyboardButton(text="❌ لغو انتخاب", style="danger")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
    await callback.answer()
    # The inline management menu and the temporary reply-keyboard picker must
    # never be visible together.
    await callback.message.edit_text(
        "📂 <b>انتخاب گروه کلاس</b>\n\n"
        "درخواست انتخاب گروه در پیام بعدی نمایش داده می‌شه. برای برگشت، «لغو انتخاب» رو بزن.",
        reply_markup=None,
    )
    await callback.message.answer(
        LINE_BREAK.join([
            "📂 <b>انتخاب گروه کلاس</b>",
            "اول ربات ClassMate رو به گروه اضافه کن تا عضو گروه باشه. لازم نیست دسترسی‌ها رو دستی تنظیم کنی.",
            "تلگرام فقط گروه‌هایی رو نشون می‌ده که مدیرشون هستی. با انتخاب گروه، دسترسی‌های درخواستی به ربات داده می‌شه.",
            "بعد از انتخاب و بررسی دسترسی‌ها، گروه مستقیم به همین کلاس وصل می‌شه.",
        ]),
        reply_markup=picker,
    )


@router.message(GroupLinkForm.selecting, F.text.in_({"❌ لغو انتخاب", "❌ انصراف"}))
async def cancel_group_picker_message(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    data = await state.get_data()
    class_id = data.get("group_class_id")
    origin = data.get("group_origin", "classes")
    page = int(data.get("group_page", 0) or 0)
    await _return_to_group_management(
        message,
        state,
        session,
        class_id=int(class_id) if class_id else None,
        origin=origin,
        page=page,
        notice="❎ انتخاب گروه لغو شد.",
    )


@router.message(GroupLinkForm.selecting, F.chat_shared)
async def group_chat_selected(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    shared = message.chat_shared
    data = await state.get_data()
    class_id = data.get("group_class_id")
    origin = data.get("group_origin", "classes")
    origin_page = int(data.get("group_page", 0) or 0)

    if message.chat.type != "private" or message.from_user is None:
        await state.clear()
        await message.answer("انتخاب گروه رو فقط از گفت‌وگوی خصوصی ربات انجام بده.")
        return
    if not class_id or shared.request_id != int(class_id):
        await _return_to_group_management(
            message,
            state,
            session,
            class_id=int(class_id) if class_id else None,
            origin=origin,
            page=origin_page,
            notice="درخواست انتخاب گروه معتبر نیست. از مدیریت همون کلاس دوباره شروع کن.",
        )
        return

    actor = await get_user(session, message.from_user, private=True)
    if not await is_class_manager(session, actor, int(class_id)):
        await _return_to_group_management(
            message,
            state,
            session,
            class_id=None,
            origin=origin,
            page=origin_page,
            notice="دسترسی مدیریت این کلاس برای حساب تو فعّال نیست.",
        )
        return

    try:
        chat = await message.bot.get_chat(shared.chat_id)
        bot_user = await message.bot.get_me()
        bot_member = await message.bot.get_chat_member(
            chat_id=shared.chat_id,
            user_id=bot_user.id,
        )
        actor_member = await message.bot.get_chat_member(
            chat_id=shared.chat_id,
            user_id=message.from_user.id,
        )

        if chat.type not in {"group", "supergroup"} or shared.chat_id >= 0:
            raise ValueError("فقط گروه یا سوپرگروه تلگرام رو می‌تونی ثبت کنی.")
        if bot_member.status not in {"administrator", "creator"}:
            raise PermissionError("قبل از انتخاب، ربات باید در گروه مدیر شده باشه.")
        if actor_member.status not in {"administrator", "creator"}:
            raise PermissionError("فقط مدیر یا مالک همون گروه می‌تونه اون رو به کلاس وصل کنه.")

        class_context = await get_class_with_school(session, int(class_id))
        if class_context is None:
            raise ValueError("این کلاس یا مدرسه دیگه فعّال نیست.")
        title = chat.title or str(shared.chat_id)

        # Create and consume the one-time token internally: no manual copy/paste step.
        async with session.begin_nested():
            code, _, _ = await issue_class_group_link_code(
                session,
                class_id=int(class_id),
                actor=actor,
            )
            linked_class = await connect_group_by_code(
                session,
                code=code,
                chat_id=int(shared.chat_id),
                chat_title=title,
                actor=actor,
                bot_is_admin=True,
                actor_is_admin=True,
            )
            student_code = make_code(12)
            linked_class.member_join_code_hash = hash_code(student_code)
            linked_class.member_join_code_expires_at = None
            linked_class.member_join_code_token = student_code
            linked_class.member_invite_reminder_next_at = datetime.now(timezone.utc) + timedelta(hours=48)
        await session.commit()
    except (TelegramAPIError, PermissionError, ValueError) as exc:
        await _return_to_group_management(
            message,
            state,
            session,
            class_id=int(class_id),
            origin=origin,
            page=origin_page,
            notice=(
                f"❌ گروه ثبت نشد: {escape(str(exc))}\n"
                "دسترسی‌ها رو بررسی کن و از همین پنل دوباره تلاش کن."
            ),
        )
        return

    bot_username = bot_user.username
    if not bot_username:
        await _return_to_group_management(
            message,
            state,
            session,
            class_id=int(class_id),
            origin=origin,
            page=origin_page,
            notice=(
                "⚠️ گروه وصل شد، اما نام کاربری ربات برای ساخت لینک عضویت در دسترس نیست."
            ),
        )
        return

    student_url = f"https://t.me/{bot_username}?start=join_{student_code}"
    class_name = escape(linked_class.name)
    group_title = escape(title)
    actor_name = escape(actor.full_name or "مدیر گروه")
    group_notice_sent = True
    try:
        await message.bot.send_message(
            chat_id=shared.chat_id,
            text=(
                "✅ <b>گروه به ClassMate وصل شد</b>\n"
                f"🏫 کلاس: <b>{class_name}</b>\n"
                f"👥 گروه: <b>{group_title}</b>\n"
                f"👤 ثبت‌کننده: <a href=\"tg://user?id={actor.telegram_id}\">{actor_name}</a>\n\n"
                "از این به بعد، اطلاعیه‌ها و پیام‌های آموزشی این کلاس در همین گروه ارسال می‌شن."
            ),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(
                        text="🎓 ورود دانش‌آموزان به کلاس",
                        url=student_url,
                        style="success",
                    )
                ]]
            ),
        )
    except TelegramAPIError:
        group_notice_sent = False
        logger.exception(
            "Group was linked but confirmation could not be posted",
            extra={"class_id": int(class_id), "chat_id": int(shared.chat_id)},
        )

    if group_notice_sent:
        # The initial group post already carries the same join deep link. Count
        # it as the first delivered invite so the recurring reminder starts
        # 48 hours after that successful Telegram send.
        sent_at = datetime.now(timezone.utc)
        linked_class.member_invite_reminder_last_sent_at = sent_at
        linked_class.member_invite_reminder_next_at = sent_at + timedelta(hours=48)
        await session.commit()

    confirmation = (
        "✅ <b>گروه با موفقیت وصل شد</b>\n"
        f"🏫 کلاس: <b>{class_name}</b>\n"
        f"👥 گروه: <b>{group_title}</b>\n\n"
        "گروه به‌صورت خودکار وصل شد و لینک عضویت دانش‌آموزها آماده‌ست."
    )
    if not group_notice_sent:
        confirmation += (
            "\n\n⚠️ گروه وصل شد، اما پیام تأیید داخل گروه ارسال نشد؛ "
            "دسترسی ارسال پیام ربات رو بررسی کن."
        )
    confirmation += f"\n\n🔗 <a href=\"{student_url}\">لینک ورود دانش‌آموزان</a>"

    # Success feedback first; then return directly to the same group-management
    # panel. Do not append the main reply keyboard or a second back button.
    await _return_to_group_management(
        message,
        state,
        session,
        class_id=int(class_id),
        origin=origin,
        page=origin_page,
        notice=confirmation,
    )
