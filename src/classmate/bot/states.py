from aiogram.fsm.state import State, StatesGroup


class JoinForm(StatesGroup):
    code = State()


class GroupLinkForm(StatesGroup):
    code = State()
    selecting = State()


class BroadcastForm(StatesGroup):
    content = State()
    confirm = State()


class ReminderEventForm(StatesGroup):
    title = State()
    event_date = State()
    details = State()


class ReminderIntervalForm(StatesGroup):
    hours = State()


class ReminderSendForm(StatesGroup):
    confirm = State()


class ReminderTemplateForm(StatesGroup):
    template = State()
