# VeriMeet IoT Client (Raspberry Pi Zero 2 W)

Програмне забезпечення IoT-записувача системи «VeriMeet» на Python 3 (ЛР №4). Працює через шар апаратної абстракції (`gpiozero` + `MockFactory` на ПК/Docker або нативний `lgpio` на реальній платі Raspberry Pi Zero 2 W).

## Швидкий старт (Windows / Linux, режим симуляції)

```powershell
cd iot_client
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.cli run
```

Після запуску відкрийте:
- Консоль емулятора плати: `http://127.0.0.1:8080/simulator`
- Специфікація Local API: `http://127.0.0.1:8080/docs`

Стандартний ключ локального API: `verimeet-local-dev-key` (заголовок `X-Local-Api-Key`).

## Основні команди CLI

```powershell
python -m app.cli provision --server-url https://localhost:8443 --device-token <TOKEN> --ca-cert <PATH_TO_CA>
python -m app.cli config show
python -m app.cli config set audio_source microphone
python -m app.cli config set offline_mode true
python -m app.cli config export --output backup_cfg.json
python -m app.cli config import --input backup_cfg.json
python -m app.cli diagnose
python -m app.cli queue
python -m app.cli sync
python -m app.cli export-openapi --output docs/openapi.json
```

## Тестування

```powershell
pytest -v
```

## Розгортання на реальній Raspberry Pi Zero 2 W

1. Скопіюйте `iot_client/` та `deploy/rpi/` на плату (Raspberry Pi OS Lite Bookworm).
2. Виконайте:
   ```bash
   sudo bash deploy/rpi/setup_rpi.sh
   ```
3. Вкажіть `server_url`, `device_token` і `hardware_mode=rpi_gpio` (через CLI `provision` або `config set`).
4. Перезапустіть сервіс: `sudo systemctl restart verimeet-iot`.
