from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SUPPORTED_LOCALES = ("uk", "en")

LOCALE_METADATA: dict[str, dict[str, str]] = {
    "uk": {"charset": "UTF-8", "direction": "ltr", "language_name": "Українська"},
    "en": {"charset": "UTF-8", "direction": "ltr", "language_name": "English"},
}

# Explicit Ukrainian alphabet order so ґ, є, і, ї sort according to Ukrainian orthography
_UK_ALPHABET = "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя"
_UK_ORDER: dict[str, int] = {ch: idx for idx, ch in enumerate(_UK_ALPHABET)}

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
    "admin_cannot_demote_last": {
        "uk": "Неможливо понизити роль або деактивувати останнього активного адміністратора системи.",
        "en": "Cannot demote or deactivate the last active system administrator.",
    },
    "invalid_setting_value": {
        "uk": "Некоректне значення системного налаштування.",
        "en": "Invalid system setting value.",
    },
    "setting_not_found": {
        "uk": "Системне налаштування не знайдено.",
        "en": "System setting not found.",
    },
    "invalid_wav_file": {
        "uk": "Файл не є коректним PCM WAV-аудіозаписом.",
        "en": "File is not a valid PCM WAV audio recording.",
    },
    "no_audio_uploaded": {
        "uk": "Для цієї зустрічі ще не завантажено жодного аудіофайлу.",
        "en": "No audio files have been uploaded for this meeting yet.",
    },
    "no_transcript_available": {
        "uk": "Відсутній транскрипт або джерело для формування підсумку.",
        "en": "No transcript segments available to process.",
    },
    "meeting_start_required": {
        "uk": "Для автоматичного розрахунку зміщення події необхідно вказати час початку зустрічі (started_at).",
        "en": "Meeting start time (started_at) is required to auto-calculate marker offset.",
    },
    "backup_not_found": {
        "uk": "Резервну копію не знайдено.",
        "en": "Backup archive not found.",
    },
    "backup_corrupted": {
        "uk": "Резервна копія пошкоджена або контрольна сума SHA-256 не збігається.",
        "en": "Backup archive is corrupted or SHA-256 checksum mismatch.",
    },
    "import_invalid": {
        "uk": "Некоректний формат або вміст файлу для імпорту даних.",
        "en": "Invalid format or payload for data import.",
    },
    "cert_not_found": {
        "uk": "Сертифікат безпеки не знайдено.",
        "en": "Security certificate not found.",
    },
    "cert_already_revoked": {
        "uk": "Цей сертифікат уже було відкликано.",
        "en": "This certificate has already been revoked.",
    },
    "ca_not_initialized": {
        "uk": "Кореневий центр сертифікації (Root CA) ще не ініціалізовано.",
        "en": "Internal Root CA has not been initialized yet.",
    },
    "unsupported_export_format": {
        "uk": "Непідтримуваний формат експорту.",
        "en": "Unsupported export format.",
    },
    "provider_error": {
        "uk": "Зовнішній або локальний провайдер обробки повернув помилку.",
        "en": "Processing provider returned an error.",
    },
    "rag_no_context": {
        "uk": "У доступних стенограмах зустрічей не знайдено релевантних фрагментів для відповіді на це запитання.",
        "en": "No relevant transcript segments were found in accessible meetings to answer this question.",
    },
}

EXPORT_LABELS: dict[str, dict[str, str]] = {
    "uk": {
        "protocol_title": "Протокол зустрічі",
        "language": "Мова",
        "status": "Статус",
        "started_at": "Початок (локальний час)",
        "consent": "Згода на запис",
        "consent_verified": "Підтверджено (LED увімкнено)",
        "consent_missing": "Відсутня",
        "summary": "Підсумок зустрічі",
        "key_point": "Ключові тези",
        "decision": "Прийняті рішення",
        "open_question": "Відкриті питання",
        "tasks": "Завдання",
        "task_status_pending_approval": "Очікує погодження",
        "task_status_approved": "Погоджено",
        "task_status_done": "Виконано",
        "markers": "Мітки та фото маркерної дошки",
        "transcript": "Стенограма з таймкодами",
        "analytics": "Статистична аналітика",
        "duration": "Тривалість",
        "active_speech": "Активне мовлення",
        "sec_unit": "с",
        "wpm": "Темп мовлення (слів/хв)",
        "mic_range": "Рекомендована дистанція мікрофона",
    },
    "en": {
        "protocol_title": "Meeting Protocol",
        "language": "Language",
        "status": "Status",
        "started_at": "Started (local time)",
        "consent": "Recording consent",
        "consent_verified": "Verified (LED active)",
        "consent_missing": "Missing",
        "summary": "Meeting Summary",
        "key_point": "Key Points",
        "decision": "Decisions",
        "open_question": "Open Questions",
        "tasks": "Action Items",
        "task_status_pending_approval": "Pending approval",
        "task_status_approved": "Approved",
        "task_status_done": "Done",
        "markers": "Important Moments & Whiteboard Photos",
        "transcript": "Time-Aligned Transcript",
        "analytics": "Statistical Analytics",
        "duration": "Duration",
        "active_speech": "Active speech",
        "sec_unit": "s",
        "wpm": "Speech pace (words/min)",
        "mic_range": "Recommended microphone range",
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


def format_timecode_range(start_sec: float, end_sec: float) -> str:
    """Format a time interval as [MM:SS - MM:SS]."""
    start = format_timecode(start_sec).strip("[]")
    end = format_timecode(end_sec).strip("[]")
    return f"[{start} - {end}]"


def format_datetime_local(
    dt_utc: datetime | None, tz_name: str = "Europe/Kyiv", locale: str = "uk"
) -> str | None:
    """Convert a UTC datetime into the user's IANA timezone and locale-specific format."""
    if dt_utc is None:
        return None
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")

    local_dt = dt_utc.astimezone(tz)
    offset = local_dt.utcoffset()
    if offset is None:
        offset_str = "UTC"
    else:
        total_mins = int(offset.total_seconds() // 60)
        sign = "+" if total_mins >= 0 else "-"
        hrs, mins = divmod(abs(total_mins), 60)
        offset_str = f"UTC{sign}{hrs:02d}:{mins:02d}"

    if locale == "en":
        return f"{local_dt.strftime('%Y-%m-%d %I:%M:%S %p')} ({offset_str})"
    return f"{local_dt.strftime('%d.%m.%Y %H:%M:%S')} ({offset_str})"


def format_distance(meters: float, unit_system: str = "metric", locale: str = "uk") -> str:
    """Format physical distance according to metric or imperial measurement units."""
    if unit_system == "imperial":
        feet = meters * 3.28084
        return f"{feet:.1f} ft"
    unit = "м" if locale == "uk" else "m"
    return f"{meters:.1f} {unit}"


def format_distance_range(
    min_meters: float, max_meters: float, unit_system: str = "metric", locale: str = "uk"
) -> str:
    """Format a distance range (e.g. Raspberry Pi Zero 2 W USB mic range 3-4 m) in user units."""
    if unit_system == "imperial":
        return f"{min_meters * 3.28084:.1f}-{max_meters * 3.28084:.1f} ft"
    unit = "м" if locale == "uk" else "m"
    return f"{min_meters:.1f}-{max_meters:.1f} {unit}"


def format_storage_bytes(
    num_bytes: int, unit_system: str = "metric", locale: str = "uk"
) -> str:
    """Format storage size in metric (SI) or binary/imperial units with localized unit labels."""
    if num_bytes < 0:
        num_bytes = 0
    if unit_system == "imperial":
        # Binary MiB / GiB representation for US/imperial tech conventions
        if num_bytes >= 1024 ** 3:
            return f"{num_bytes / (1024 ** 3):.2f} GiB"
        if num_bytes >= 1024 ** 2:
            return f"{num_bytes / (1024 ** 2):.2f} MiB"
        if num_bytes >= 1024:
            return f"{num_bytes / 1024:.1f} KiB"
        return f"{num_bytes} B"

    units = ("Б", "КБ", "МБ", "ГБ") if locale == "uk" else ("B", "KB", "MB", "GB")
    value = float(num_bytes)
    idx = 0
    while value >= 1000.0 and idx < len(units) - 1:
        value /= 1000.0
        idx += 1
    if idx == 0:
        return f"{int(value)} {units[idx]}"
    return f"{value:.2f} {units[idx]}"


def locale_sort_key(value: str | None, locale: str = "uk") -> tuple[tuple[int, int, str], ...]:
    """Build a collation sort key respecting Ukrainian alphabet order (ґ, є, і, ї) and English."""
    if not value:
        return ()
    text = value.strip().casefold()
    if locale != "uk":
        return tuple((0, ord(ch), ch) for ch in text)

    key_parts: list[tuple[int, int, str]] = []
    for ch in text:
        if ch in _UK_ORDER:
            key_parts.append((1, _UK_ORDER[ch], ch))
        elif "a" <= ch <= "z":
            key_parts.append((2, ord(ch), ch))
        elif ch.isdigit():
            key_parts.append((0, ord(ch), ch))
        else:
            key_parts.append((3, ord(ch), ch))
    return tuple(key_parts)
