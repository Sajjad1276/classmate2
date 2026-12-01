"""Student onboarding: join a class with its shared ClassMate code."""

from html import escape

from aiogram import F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from classmate.bot.handlers.ui import get_user, menu_for
from classmate.bot.states import JoinForm
from classmate.services.permissions import consume_class_member_join_code

router = Router(name="onboarding")


async def _join_with_class_code(
    message: Message,
    *,
    session: AsyncSession,
    code: str,
) -> tuple[bool, str]:
    user = await get_user(session, message.from_user, private=True)
    if not user.is_active:
        return False, "حساب کاربری تو غیرفعاله."
    try:
        class_group = await consume_class_member_join_code(
            session,
            code=code,
            user=user,
        )
    except (PermissionError, ValueError) as exc:
        return False, str(exc)
    return True, f"عضویتت در کلاس <b>{escape(class_group.name)}</b> ثبت شد! 🎉"


@router.message(JoinForm.code, F.text, ~CommandStart())
async def join_class_code_input(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    if message.chat.type != "private":
        await state.clear()
        return
    if (message.text or "").strip() in {"❌ انصراف", "انصراف"}:
        await state.clear()
        user = await get_user(session, message.from_user, private=True)
        await message.answer("ورود به کلاس لغو شد. هر زمان خواستی می‌تونی دوباره تلاش کنی.", reply_markup=await menu_for(session, user))
        return
    code = (message.text or "").strip().upper()
    if code.startswith("JOIN_"):
        code = code.removeprefix("JOIN_").strip()
    if not code or len(code) > 64 or any(ch.isspace() for ch in code):
        await message.answer("این کد معتبر نیست. کد رو بدون فاصله دوباره بفرست.")
        return

    succeeded, response = await _join_with_class_code(
        message,
        session=session,
        code=code,
    )
    if succeeded:
        await state.clear()
        user = await get_user(session, message.from_user, private=True)
        await message.answer(response, reply_markup=await menu_for(session, user))
        return

    await message.answer(
        f"{response}\n\nکد رو دوباره بفرست یا برای خروج، «❌ انصراف» رو بزن."
    )
