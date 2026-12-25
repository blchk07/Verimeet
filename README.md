# VeriMeet

ПЗПІ-24-2 · Бєлей Максим

Програмна система для перетворення записів зустрічей на перевірювані знання та завдання.

## Структура проєкту

- `backend/` — серверна частина (FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 16 + pgvector)
- `iot_client/` — клієнт для Raspberry Pi Zero 2 W (gpiozero HAL, VAD/RMS, SQLite WAL черга, Local API, HTTPS-синхронізація)
- `deploy/nginx/` — конфігурація Nginx (редирект HTTP → HTTPS, TLS 1.2/1.3)
- `deploy/tls/` — автоматична генерація `VeriMeet Root CA` та серверного TLS-сертифіката
- `deploy/rpi/` — `systemd`-сервіс і скрипт встановлення на реальну Raspberry Pi Zero 2 W
- `deploy/docs/` — UML-діаграма розгортання (`deployment.puml`)
- `reports/` — звіти та відрендерені діаграми

## Локальне розгортання всієї системи (Docker Compose, ЛР5)

1. За потреби скопіюй `.env.example` у `.env` і задай власні значення (`JWT_SECRET_KEY`, `LLM_API_KEY`, порти тощо).
2. Підніми всі 4 сервіси однією командою:

```bash
docker compose up -d --build
```

Під час старту:
- `db` піднімає PostgreSQL 16 із `pgvector`;
- `backend` автоматично генерує локальний `VeriMeet Root CA` і сертифікат сервера (якщо їх ще немає в томі `verimeet_certs`), застосовує міграції Alembic і стартує API;
- `nginx` проксує HTTPS (`:443`) на `backend:8000` (і робить редирект `:80 → :443`);
- `iot_client` стартує в режимі симуляції (`gpiozero MockFactory`) і підключається до `https://nginx` із перевіркою `/certs/ca.crt`.

### Адреси сервісів

| Сервіс | URL |
|---|---|
| Backend API (HTTPS через Nginx) | `https://localhost/docs` |
| Backend API (прямий HTTP для локальної розробки) | `http://localhost:8000/docs` |
| IoT Local API / симулятор | `http://localhost:8080/simulator` |
| PostgreSQL (`pgvector`) | `localhost:5432` |

> Щоб перевірити HTTPS через `curl` без `-k`, витягни кореневий сертифікат із тому:
> ```bash
> docker compose cp nginx:/certs/ca.crt ./ca.crt
> curl --cacert ./ca.crt https://localhost/api/v1/health
> ```

### Зупинка

```bash
docker compose down      # зі збереженням даних
docker compose down -v   # з повним очищенням томів
```

### Робота з реальним мікрофоном (Windows) або Raspberry Pi

- Контейнер `iot_client` не має доступу до фізичного мікрофона Windows, тому за замовчуванням працює на `synthetic`-сигналі.
- Щоб записувати зі свого мікрофона в Docker-бекенд, запусти `iot_client` локально (`iot_client/README.md`) і вкажи адресу сервера `http://localhost:8000` (або `https://localhost` із `ca.crt`).
- Для перенесення на реальну Raspberry Pi Zero 2 W використовуй `deploy/rpi/setup_rpi.sh` і `deploy/rpi/verimeet-iot.service`.
