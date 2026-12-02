from types import SimpleNamespace

from classmate.bot.handlers.broadcast import render_broadcast_template
from classmate.bot.keyboards import main_menu, more_menu


def test_broadcast_template_personalizes_and_escapes_recipient_values():
    user = SimpleNamespace(
        telegram_id=123456,
        username="sample_user",
        full_name="Ali <Admin>",
    )

    rendered = render_broadcast_template(
        "سلام {user_name} | {user_mention} | {user_username} | {user_id} "
        "| {current_date} | {bot_name} | {bot_username}",
        user=user,
        bot_name="ClassMate <Pro>",
        bot_username="@Classmatepro_bot",
        current_date="1405/09/05",
    )

    assert "Ali &lt;Admin&gt;" in rendered
    assert "tg://user?id=123456" in rendered
    assert "@sample_user" in rendered
    assert "123456" in rendered
    assert "1405/09/05" in rendered
    assert "ClassMate &lt;Pro&gt;" in rendered
    assert "@Classmatepro_bot" in rendered


def test_management_actions_are_in_more_menu_not_the_persistent_keyboard():
    for menu in (main_menu(is_owner=True), main_menu(is_owner=False)):
        labels = [button.text for row in menu.keyboard for button in row]
        assert "🔴 مدیریت" not in labels
        assert labels[-1] == "🧰 امکانات بیشتر"

    owner_callbacks = {
        button.callback_data
        for row in more_menu(is_owner=True).inline_keyboard
        for button in row
    }
    assert {"owner:classes:0", "owner_reminders:home", "broadcast:start"} <= owner_callbacks
