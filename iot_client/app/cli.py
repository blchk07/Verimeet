"""CLI utility for running, provisioning, configuring, and diagnosing VeriMeet IoT client."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from app.config import ConfigStore
from app.hardware import HardwareController
from app.local_api import build_runtime, create_local_app
from app.storage_db import LocalQueueDB


def _cmd_run(args: argparse.Namespace) -> None:
    runtime = build_runtime(args.config)
    cfg = runtime.config_store.get()
    host = args.host or cfg.local_api_host
    port = args.port or cfg.local_api_port
    app = create_local_app(runtime)
    ssl_kw = {}
    if cfg.local_tls_cert_path and cfg.local_tls_key_path:
        ssl_kw = {"ssl_certfile": cfg.local_tls_cert_path, "ssl_keyfile": cfg.local_tls_key_path}
    uvicorn.run(app, host=host, port=port, **ssl_kw)


def _cmd_config(args: argparse.Namespace) -> None:
    store = ConfigStore(args.config)
    if args.action == "show":
        print(json.dumps(store.export_safe(), ensure_ascii=False, indent=2))
    elif args.action == "set":
        raw_val = args.value
        try:
            parsed = json.loads(raw_val)
        except ValueError:
            parsed = raw_val
        store.update({args.key: parsed})
        print(json.dumps(store.export_safe(), ensure_ascii=False, indent=2))
    elif args.action == "reset":
        store.reset(preserve_identity=not args.all)
        print(json.dumps(store.export_safe(), ensure_ascii=False, indent=2))
    elif args.action == "export":
        Path(args.output).write_text(
            json.dumps(store.export_safe(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Exported safe config to {args.output}")
    elif args.action == "import":
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        store.import_config(data.get("config", data))
        print(f"Imported config from {args.input}")


def _cmd_provision(args: argparse.Namespace) -> None:
    store = ConfigStore(args.config)
    patch: dict[str, object] = {
        "server_url": args.server_url,
        "device_token": args.device_token,
    }
    if args.ca_cert:
        patch["ca_cert_path"] = args.ca_cert
    if args.client_cert:
        patch["client_cert_path"] = args.client_cert
    if args.client_key:
        patch["client_key_path"] = args.client_key
    if args.hardware_id:
        patch["hardware_id"] = args.hardware_id
    store.update(patch)
    print(json.dumps(store.export_safe(), ensure_ascii=False, indent=2))


def _cmd_diagnose(args: argparse.Namespace) -> None:
    store = ConfigStore(args.config)
    cfg = store.get()
    report: dict[str, object] = {
        "hardware_mode": cfg.hardware_mode,
        "audio_source": cfg.audio_source,
        "server_url": cfg.server_url,
        "has_device_token": bool(cfg.device_token),
        "ca_cert_exists": bool(cfg.ca_cert_path and Path(cfg.ca_cert_path).is_file()),
        "gpio_ok": False,
        "sounddevice_available": False,
    }
    hw = HardwareController(
        mode=cfg.hardware_mode,
        button_pin=cfg.button_gpio_pin,
        led_pin=cfg.led_gpio_pin,
        debounce_ms=cfg.debounce_ms,
    )
    try:
        hw.set_led_state("recording")
        report["gpio_ok"] = hw.is_led_on()
        hw.set_led_state("off")
    finally:
        hw.close()

    try:
        import sounddevice as sd

        report["sounddevice_available"] = True
        report["input_devices"] = [
            {"index": i, "name": d["name"], "rate": d["default_samplerate"]}
            for i, d in enumerate(sd.query_devices())
            if d.get("max_input_channels", 0) > 0
        ]
    except Exception as exc:
        report["sounddevice_error"] = str(exc)

    print(json.dumps(report, ensure_ascii=False, indent=2))


def _cmd_queue(args: argparse.Namespace) -> None:
    store = ConfigStore(args.config)
    cfg = store.get()
    db = LocalQueueDB(cfg.data_path / "iot_queue.db")
    try:
        print(
            json.dumps(
                {"summary": db.queue_summary(), "sessions": db.list_sessions(locale=cfg.locale)},
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        db.close()


def _cmd_sync(args: argparse.Namespace) -> None:
    runtime = build_runtime(args.config, start_worker=False)
    try:
        hb = runtime.sync_client.send_heartbeat()
        res = runtime.sync_client.sync_once()
        print(json.dumps({"heartbeat_ok": hb, "sync": res}, ensure_ascii=False, indent=2))
    finally:
        runtime.close()


def _cmd_export_openapi(args: argparse.Namespace) -> None:
    runtime = build_runtime(args.config, start_worker=False)
    try:
        app = create_local_app(runtime, manage_lifecycle=False)
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Exported IoT Local API OpenAPI schema to {out}")
    finally:
        runtime.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="VeriMeet IoT client CLI")
    parser.add_argument("--config", default=None, help="Path to device_config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run IoT daemon, Local API, and simulator UI")
    p_run.add_argument("--host", default=None)
    p_run.add_argument("--port", type=int, default=None)
    p_run.set_defaults(func=_cmd_run)

    p_cfg = sub.add_parser("config", help="Manage IoT device configuration")
    cfg_sub = p_cfg.add_subparsers(dest="action", required=True)
    cfg_sub.add_parser("show")
    p_set = cfg_sub.add_parser("set")
    p_set.add_argument("key")
    p_set.add_argument("value")
    p_reset = cfg_sub.add_parser("reset")
    p_reset.add_argument("--all", action="store_true")
    p_exp = cfg_sub.add_parser("export")
    p_exp.add_argument("--output", required=True)
    p_imp = cfg_sub.add_parser("import")
    p_imp.add_argument("--input", required=True)
    p_cfg.set_defaults(func=_cmd_config)

    p_prov = sub.add_parser("provision", help="Configure server URL, token, and TLS/mTLS certs")
    p_prov.add_argument("--server-url", required=True)
    p_prov.add_argument("--device-token", required=True)
    p_prov.add_argument("--ca-cert", default=None)
    p_prov.add_argument("--client-cert", default=None)
    p_prov.add_argument("--client-key", default=None)
    p_prov.add_argument("--hardware-id", default=None)
    p_prov.set_defaults(func=_cmd_provision)

    p_diag = sub.add_parser("diagnose", help="Check GPIO, audio devices, and config")
    p_diag.set_defaults(func=_cmd_diagnose)

    p_q = sub.add_parser("queue", help="Show local SQLite offline queue status")
    p_q.set_defaults(func=_cmd_queue)

    p_sync = sub.add_parser("sync", help="Trigger immediate heartbeat and queue sync")
    p_sync.set_defaults(func=_cmd_sync)

    p_oa = sub.add_parser("export-openapi", help="Export Local API OpenAPI 3.1 JSON")
    p_oa.add_argument("--output", default="docs/openapi.json")
    p_oa.set_defaults(func=_cmd_export_openapi)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
