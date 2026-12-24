"""Ukrainian/English localization, timezone, unit formatting, and collation helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SUPPORTED_LOCALES = ("uk", "en")

LOCALE_METADATA: dict[str, dict[str, str]] = {
    "uk": {"charset": "UTF-8", "direction": "ltr", "language_name": "Українська"},
    "en": {"charset": "UTF-8", "direction": "ltr", "language_name": "English"},
}

_UK_ALPHABET = "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя"
_UK_ORDER: dict[str, int] = {ch: idx for idx, ch in enumerate(_UK_ALPHABET)}

MESSAGES: dict[str, dict[str, str]] = {
    "unauthorized_local": {
        "uk": "Недійсний або відсутній ключ локального API (X-Local-Api-Key).",
        "en": "Invalid or missing local API key (X-Local-Api-Key).",
    },
    "consent_required": {
        "uk": "Запис заблоковано: потрібна явна згода учасників (LE-1).",
        "en": "Recording blocked: explicit participant consent is required (LE-1).",
    },
    "led_required": {
        "uk": "Запис заблоковано: світлодіодний індикатор запису не увімкнено (LE-1).",
        "en": "Recording blocked: visible recording LED indicator is not lit (LE-1).",
    },
    "low_storage": {
        "uk": "Недостатньо вільного місця на MicroSD ({free_mb} МБ < {min_mb} МБ, BR-4).",
        "en": "Insufficient MicroSD free space ({free_mb} MB < {min_mb} MB, BR-4).",
    },
    "session_already_active": {
        "uk": "Сесія запису вже активна.",
        "en": "A recording session is already active.",
    },
    "no_active_session": {
        "uk": "Немає активної сесії запису.",
        "en": "No active recording session.",
    },
    "session_not_paused": {
        "uk": "Сесія зараз не на паузі.",
        "en": "Recording session is not paused.",
    },
    "session_already_paused": {
        "uk": "Сесія вже на паузі.",
        "en": "Recording session is already paused.",
    },
    "session_not_found": {
        "uk": "Локальну сесію запису не знайдено.",
        "en": "Local recording session not found.",
    },
    "chunk_not_found": {
        "uk": "Аудіоблок не знайдено на пристрої.",
        "en": "Audio chunk not found on device.",
    },
    "invalid_config": {
        "uk": "Некоректне значення параметра конфігурації: {field}.",
        "en": "Invalid configuration parameter value: {field}.",
    },
    "audio_device_unavailable": {
        "uk": "Не вдалося відкрити аудіопристрій або мікрофон.",
        "en": "Failed to open audio input device or microphone.",
    },
    "wav_input_missing": {
        "uk": "Вказаний вхідний WAV-файл не знайдено.",
        "en": "Configured input WAV file was not found.",
    },
    "provision_auth_failed": {
        "uk": "Помилка авторизації на сервері (перевірте email, пароль або роль organizer/admin).",
        "en": "Server authentication failed (check email, password, or organizer/admin role).",
    },
    "provision_failed": {
        "uk": "Не вдалося прив'язати пристрій до сервера: {detail}",
        "en": "Failed to pair device with server: {detail}",
    },
    "quality_good": {"uk": "Добра", "en": "Good"},
    "quality_noisy": {"uk": "Шумно", "en": "Noisy"},
    "quality_too_quiet": {"uk": "Занадто тихо", "en": "Too quiet"},
    "quality_silent": {"uk": "Тиша", "en": "Silent"},
    "state_idle": {"uk": "Очікування", "en": "Idle"},
    "state_recording": {"uk": "Йде запис", "en": "Recording"},
    "state_paused": {"uk": "Пауза", "en": "Paused"},
    "state_low_storage": {"uk": "Мало пам'яті", "en": "Low storage"},
    "state_error": {"uk": "Помилка", "en": "Error"},
}


def resolve_locale(accept_language: str | None, fallback: str = "uk") -> str:
    """Resolve supported locale ('uk' or 'en') from Accept-Language header."""
    if accept_language:
        for part in accept_language.split(","):
            lang = part.split(";")[0].strip().lower()
            short = lang.split("-")[0]
            if short in SUPPORTED_LOCALES:
                return short
    return fallback if fallback in SUPPORTED_LOCALES else "uk"


def t(key: str, locale: str = "uk", **kwargs: object) -> str:
    """Translate message key to Ukrainian or English."""
    entry = MESSAGES.get(key)
    if not entry:
        return key
    template = entry.get(locale) or entry.get("uk") or key
    return template.format(**kwargs) if kwargs else template


def format_timecode(seconds: float) -> str:
    """Format non-negative offset in seconds as [MM:SS]."""
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"[{minutes:02d}:{secs:02d}]"


def to_local_datetime(dt_utc: datetime, tz_name: str = "Europe/Kyiv") -> datetime:
    """Convert UTC datetime into the configured IANA local timezone."""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone.utc
    return dt_utc.astimezone(tz)


def format_datetime_local(
    dt_utc: datetime | None, tz_name: str = "Europe/Kyiv", locale: str = "uk"
) -> str | None:
    """Convert UTC datetime into IANA local timezone with locale-specific format."""
    if dt_utc is None:
        return None
    local_dt = to_local_datetime(dt_utc, tz_name)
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


def format_storage_mb(free_mb: int, unit_system: str = "metric", locale: str = "uk") -> str:
    """Format storage capacity in metric (SI MB/GB) or imperial/binary (MiB/GiB) units."""
    if free_mb < 0:
        free_mb = 0
    if unit_system == "imperial":
        if free_mb >= 1024:
            return f"{free_mb / 1024.0:.2f} GiB"
        return f"{free_mb} MiB"
    if free_mb >= 1000:
        unit = "ГБ" if locale == "uk" else "GB"
        return f"{free_mb / 1000.0:.2f} {unit}"
    unit = "МБ" if locale == "uk" else "MB"
    return f"{free_mb} {unit}"


def format_distance_range(
    min_meters: float, max_meters: float, unit_system: str = "metric", locale: str = "uk"
) -> str:
    """Format microphone effective distance range (3-4 m) in metric or imperial units."""
    if unit_system == "imperial":
        return f"{min_meters * 3.28084:.1f}-{max_meters * 3.28084:.1f} ft"
    unit = "м" if locale == "uk" else "m"
    return f"{min_meters:.1f}-{max_meters:.1f} {unit}"


def locale_sort_key(value: str | None, locale: str = "uk") -> tuple[tuple[int, int, str], ...]:
    """Build collation sort key honoring Ukrainian alphabet order (ґ, є, і, ї)."""
    if not value:
        return ()
    text = value.strip().casefold()
    if locale != "uk":
        return tuple((0, ord(ch), ch) for ch in text)

    parts: list[tuple[int, int, str]] = []
    for ch in text:
        if ch in _UK_ORDER:
            parts.append((1, _UK_ORDER[ch], ch))
        elif "a" <= ch <= "z":
            parts.append((2, ord(ch), ch))
        elif ch.isdigit():
            parts.append((0, ord(ch), ch))
        else:
            parts.append((3, ord(ch), ch))
    return tuple(parts)
