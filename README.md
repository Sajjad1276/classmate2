# ClassMate 2

Learner-facing Telegram classroom companion. ClassMate 2 now focuses exclusively on student education workflows; all platform, school, class, content, approval and administrative operations belong in the separate `classmatework` repository.

## UX principles
- Persistent learner reply keyboard as home
- Inline panels for video courses, paginated session lists and progress states
- Student onboarding through an invitation code
- Class-scoped access checks on every course and session action

## Quick start
```bash
cp .env.example .env
# Set BOT_TOKEN and POSTGRES_PASSWORD in .env.
docker compose up --build
```

## Learner flows
1. `/start` → learner menu
2. **🔑 ورود با کد دعوت** → join an existing class
3. **📊 وضعیت امروز** → today's timetable, upcoming homework, exams and announcements
4. **🎬 ویدیو تدریس** → browse published courses, watch ordered sessions copied from the private Telegram media channel, and mark sessions complete
5. **🏫 کلاس‌های من** → view enrolled classes and manage the linked Telegram group when authorized
6. **🧰 امکانات بیشتر** → notification preferences, help and support
7. **🆘 پشتیبانی** → direct support via `@Mizanup`

## Group association
Class managers can open **🏫 کلاس‌های من** → **ثبت گروه / مدیریت گروه** and choose a Telegram group from the private bot chat. The Telegram picker requests baseline administrator rights and shows groups where the user is an administrator and ClassMate is already a member. When the manager selects a group, Telegram grants those requested rights where permitted; the bot then verifies both administrator statuses server-side, links the group automatically, and sends confirmation privately and in the group with the learner join link.

## Scope boundary
ClassMate 2 keeps learner-facing video course discovery, session delivery and explicit completion tracking, plus the minimum class-group association needed for class notifications. Course authoring, video uploads to the private Telegram storage channel, publishing and class-course assignment remain in the separate `classmatework` repository. PostgreSQL stores course/session metadata and Telegram `chat_id` + `message_id` references only; it never stores video binaries.

## Stack
Python 3.12 · aiogram 3 · SQLAlchemy 2 · PostgreSQL · Redis · Docker

## Database and delivery
The database migrations remain forward-compatible historical records. Existing management-related database tables/columns are preserved by migrations for safe deployment and data retention, but they are no longer mapped to active application behavior in ClassMate 2.

Transactional learner notifications continue to use the Telegram outbox and the worker's at-least-once delivery guarantees.
