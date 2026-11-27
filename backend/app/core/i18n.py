from __future__ import annotations

SUPPORTED_LOCALES = ("uk", "en")

MESSAGES: dict[str, dict[str, str]] = {
    "email_exists": {
        "uk": "Користувач із такою електронною поштою вже існує.",
        "en": "User with this email already exists.",
    },
    "invalid_credentials": {
        "uk": "Невірна електронна пошта або пароль.",
        "en": "Invalid email or password.",
    },
    "inactive_user": {
        "uk": "Обліковий запис деактивовано.",
        "en": "User account is inactive.",
    },
    "invalid_token": {
        "uk": "Недійсний або прострочений токен авторизації.",
        "en": "Invalid or expired authentication token.",
    },
    "forbidden": {
        "uk": "Недостатньо прав для виконання цієї дії.",
        "en": "Insufficient permissions for this action.",
    },
    "not_found": {
        "uk": "Запитаний ресурс не знайдено.",
        "en": "Requested resource was not found.",
    },
    "device_exists": {
        "uk": "Пристрій із таким hardware_id вже зареєстровано.",
        "en": "Device with this hardware_id is already registered.",
    },
    "invalid_device_token": {
        "uk": "Недійсний токен або пристрій неактивний.",
        "en": "Invalid or inactive IoT device token.",
    },
    "meeting_not_found": {
        "uk": "Зустріч не знайдено.",
        "en": "Meeting not found.",
    },
    "user_not_found": {
        "uk": "Користувача не знайдено.",
        "en": "User not found.",
    },
    "participant_exists": {
        "uk": "Користувач вже є учасником цієї зустрічі.",
        "en": "User is already a participant of this meeting.",
    },
    "owner_already_has_access": {
        "uk": "Власник зустрічі вже має повний доступ і не може бути доданий як учасник.",
        "en": "Meeting owner already has full access and cannot be added as a participant.",
    },
    "consent_required": {
        "uk": "Завантаження аудіо заборонено без зафіксованої явної згоди та увімкненого LED-індикатора.",
        "en": "Audio upload is forbidden without recorded explicit consent and active LED indicator.",
    },
    "consent_already_exists": {
        "uk": "Згода на запис цієї зустрічі вже зафіксована.",
        "en": "Recording consent for this meeting is already recorded.",
    },
    "consent_led_required": {
        "uk": "Запис неможливий без увімкненого видимого світлодіодного індикатора (led_on=true).",
        "en": "Recording cannot start without visible LED indicator enabled (led_on=true).",
    },
    "audio_chunk_exists": {
        "uk": "Аудіоблок із таким порядковим номером уже завантажено для цієї зустрічі.",
        "en": "Audio chunk with this index is already uploaded for this meeting.",
    },
    "checksum_mismatch": {
        "uk": "Контрольна сума SHA-256 завантаженого файлу не збігається з очікуваною.",
        "en": "Uploaded file SHA-256 checksum does not match expected value.",
    },
    "file_too_large": {
        "uk": "Розмір завантаженого файлу перевищує допустимий ліміт.",
        "en": "Uploaded file exceeds maximum allowed size.",
    },
    "storage_error": {
        "uk": "Помилка збереження або читання файлу у сховищі.",
        "en": "Storage read/write error occurred.",
    },
    "summary_out_of_range": {
        "uk": "Часовий інтервал тези підсумку виходить за межі тривалості аудіозапису.",
        "en": "Summary item time interval exceeds meeting audio duration.",
    },
    "task_not_found": {
        "uk": "Завдання не знайдено.",
        "en": "Task not found.",
    },
    "task_approve_assignee_only": {
        "uk": "Погодити завдання може лише призначений виконавець.",
        "en": "Only the assigned user can approve this task.",
    },
    "task_already_processed": {
        "uk": "Завдання вже погоджене або виконане.",
        "en": "Task is already approved or completed.",
    },
    "task_must_be_approved_first": {
        "uk": "Завдання не можна позначити виконаним до його погодження виконавцем.",
        "en": "Task cannot be marked as done before assignee approval.",
    },
    "task_assignee_not_participant": {
        "uk": "Виконавцем завдання може бути лише власник або учасник цієї зустрічі.",
        "en": "Task assignee must be the meeting owner or an added meeting participant.",
    },
    "marker_not_found": {
        "uk": "Мітку або фото дошки не знайдено.",
        "en": "Meeting marker not found.",
    },
    "marker_photo_missing": {
        "uk": "Для цієї мітки фотографія відсутня.",
        "en": "No photo is attached to this marker.",
    },
    "db_error": {
        "uk": "Помилка під час виконання операції з базою даних.",
        "en": "Database operation failed.",
    },
    "session_device_mismatch": {
        "uk": "Ця сесія зустрічі не належить поточному IoT-пристрою.",
        "en": "Meeting session does not belong to this IoT device.",
    },
}


def resolve_locale(accept_language: str | None, fallback: str = "uk") -> str:
    """Resolve supported locale ('uk' or 'en') from Accept-Language header."""
    if not accept_language:
        return fallback if fallback in SUPPORTED_LOCALES else "uk"

    for part in accept_language.split(","):
        lang = part.split(";")[0].strip().lower()
        short = lang.split("-")[0]
        if short in SUPPORTED_LOCALES:
            return short

    return fallback if fallback in SUPPORTED_LOCALES else "uk"


def t(key: str, locale: str = "uk", **kwargs: object) -> str:
    """Translate message key for the given locale with optional formatting args."""
    entry = MESSAGES.get(key)
    if not entry:
        return key
    template = entry.get(locale) or entry.get("uk") or key
    return template.format(**kwargs) if kwargs else template


def format_timecode(seconds: float) -> str:
    """Format non-negative offset in seconds as [MM:SS] for verifiable citations."""
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"[{minutes:02d}:{secs:02d}]"
