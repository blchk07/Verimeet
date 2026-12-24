"""Hardware Abstraction Layer (HAL) over official gpiozero for button and LED."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Literal

from gpiozero import LED, Button, Device
from gpiozero.pins.mock import MockFactory

LedMode = Literal["off", "recording", "paused", "error"]


class HardwareController:
    """Controls the physical or simulated tactile button (GPIO17) and LED (GPIO27)."""

    def __init__(
        self,
        *,
        mode: Literal["simulated", "rpi_gpio"] = "simulated",
        button_pin: int = 17,
        led_pin: int = 27,
        debounce_ms: int = 50,
        hold_time_sec: float = 2.0,
    ) -> None:
        self.mode = mode
        self.button_pin = button_pin
        self.led_pin = led_pin
        self.hold_time_sec = max(0.1, float(hold_time_sec))
        self._lock = threading.RLock()
        self._led_mode: LedMode = "off"
        self._on_press_cb: Callable[[], None] | None = None
        self._on_hold_cb: Callable[[], None] | None = None
        self._held_triggered: bool = False
        self._pin_factory = MockFactory() if mode == "simulated" else None

        if self._pin_factory is not None:
            Device.pin_factory = self._pin_factory

        factory_kw = {"pin_factory": self._pin_factory} if self._pin_factory is not None else {}
        self.led = LED(led_pin, **factory_kw)
        self.button = Button(
            button_pin,
            pull_up=True,
            bounce_time=max(0.01, debounce_ms / 1000.0),
            hold_time=self.hold_time_sec,
            **factory_kw,
        )
        self.button.when_held = self._handle_held
        self.button.when_released = self._handle_released

    @property
    def led_mode(self) -> LedMode:
        with self._lock:
            return self._led_mode

    def is_led_on(self) -> bool:
        """Query the actual gpiozero LED pin state (enforces LE-1 anti-covert-recording)."""
        with self._lock:
            return bool(self.led.is_lit)

    def set_led_state(self, mode: LedMode) -> None:
        """Set LED behavior: off, solid on (recording), slow blink (paused), fast blink (error)."""
        with self._lock:
            self._led_mode = mode
            if mode == "off":
                self.led.off()
            elif mode == "recording":
                self.led.on()
            elif mode == "paused":
                self.led.blink(on_time=0.6, off_time=0.6, background=True)
            elif mode == "error":
                self.led.blink(on_time=0.15, off_time=0.15, background=True)

    def _handle_held(self) -> None:
        with self._lock:
            self._held_triggered = True
            cb = self._on_hold_cb
        if cb is not None:
            cb()

    def _handle_released(self) -> None:
        with self._lock:
            if self._held_triggered:
                self._held_triggered = False
                return
            cb = self._on_press_cb
        if cb is not None:
            cb()

    def on_button_press(self, callback: Callable[[], None]) -> None:
        """Register callback invoked on short button press (on release before hold_time)."""
        with self._lock:
            self._on_press_cb = callback

    def on_button_hold(self, callback: Callable[[], None]) -> None:
        """Register callback invoked when the button is held for hold_time_sec."""
        with self._lock:
            self._on_hold_cb = callback

    def simulate_button_press(self, hold_sec: float = 0.05) -> None:
        """Trigger a virtual short press through gpiozero MockPin when running simulated."""
        if self._pin_factory is None:
            raise RuntimeError("Button simulation is only available in hardware_mode='simulated'")
        pin = self.button.pin
        pin.drive_low()
        time.sleep(max(0.01, min(hold_sec, self.hold_time_sec * 0.5)))
        pin.drive_high()

    def simulate_button_hold(self, hold_sec: float | None = None) -> None:
        """Trigger a virtual long press (hold) through gpiozero MockPin when running simulated."""
        if self._pin_factory is None:
            raise RuntimeError("Button simulation is only available in hardware_mode='simulated'")
        duration = hold_sec if hold_sec is not None else self.hold_time_sec + 0.15
        pin = self.button.pin
        pin.drive_low()
        time.sleep(max(self.hold_time_sec + 0.05, duration))
        pin.drive_high()

    def close(self) -> None:
        """Turn off LED and release GPIO pin resources."""
        with self._lock:
            try:
                self.led.off()
            finally:
                self.button.close()
                self.led.close()
