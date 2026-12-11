"""Write a generated flight-test project for trying GRAD on a long record.

    uv run python tools/make_test_project.py --hours 2 --rate 100 --out flight.gradproj
    uv run python tools/make_test_project.py --hours 2 --rate 100 --clock --out flight-clock.gradproj

The project has a time column and ten parameters: load steps and a bending moment, two strain-gauge
bridges that respond to both (with noise and drift, for XY plots and calibration), vibration with known
7.5 Hz and 21 Hz components (for the spectrum), a flight profile, white noise, and a sensor with empty
(NaN) stretches. Names use Cyrillic, dots, spaces and commas, as real recordings do. One derived parameter,
`Сумма мостов`, is defined by a formula. With `--clock` the time column is time of day from 09:30:00.

The values are random but repeatable: the same arguments and `--seed` give the same file.
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import numpy as np

from grad.core import fileformat
from grad.core.formulas import quote_name
from grad.core.loaders.base import build_project
from grad.core.project import Project

TIME = "Время"
LOAD = "Нагрузка, кН"
MOMENT = "Момент, кН·м"
BRIDGE_1 = "Мост 1.T"
BRIDGE_2 = "Мост 2.T"
VIBRATION = "Вибрация 1"
ALTITUDE = "Высота, м"
SPEED = "Скорость, км/ч"
LOAD_FACTOR = "Перегрузка ny"
NOISE = "Шум"
GAPPY = "Датчик с пропусками"
BRIDGE_SUM = "Сумма мостов"

#: Time of day of the first sample with `--clock`, in seconds after midnight (09:30:00).
CLOCK_START_S = 9.5 * 3600
#: The date the clock-time column counts from (the time origin), fixed so files are repeatable.
CLOCK_DATE = datetime(2026, 12, 11)
#: Known vibration components, for checking the spectrum: (frequency in Hz, amplitude in g).
VIBRATION_TONES = ((7.5, 0.8), (21.0, 0.3))
#: The two bridges as gain on load, gain on moment and offset, in mV.
BRIDGE_GAINS = {BRIDGE_1: (0.002, 0.0005, 0.05), BRIDGE_2: (-0.0015, 0.0012, -0.02)}


def load_steps(t: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A staircase of load levels held for one to four minutes, joined by ten-second ramps."""
    duration = float(t[-1] - t[0]) if t.size else 0.0
    edges = [0.0]
    while edges[-1] < duration:
        edges.append(edges[-1] + rng.uniform(60.0, 240.0))
    levels = rng.choice(np.arange(0.0, 25.0, 5.0), size=len(edges))
    levels[0] = 0.0
    elapsed = t - t[0]
    index = np.clip(np.searchsorted(edges, elapsed, side="right") - 1, 0, len(levels) - 1)
    start = np.asarray(edges)[index]
    previous = levels[np.maximum(index - 1, 0)]
    ramp = np.clip((elapsed - start) / 10.0, 0.0, 1.0)
    return previous + (levels[index] - previous) * ramp


def flight_profile(t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Altitude (m) and speed (km/h): climb over the first sixth, cruise, descend over the last sixth."""
    elapsed = t - t[0] if t.size else t
    duration = max(float(elapsed[-1]), 1.0) if t.size else 1.0
    phase = elapsed / duration
    climb = np.clip(phase * 6.0, 0.0, 1.0)
    descent = np.clip((1.0 - phase) * 6.0, 0.0, 1.0)
    shape = np.minimum(climb, descent)
    smooth = shape * shape * (3.0 - 2.0 * shape)
    altitude = 6000.0 * smooth + 50.0 * np.sin(2 * np.pi * elapsed / 600.0) * smooth
    speed = 250.0 + 450.0 * smooth + 10.0 * np.sin(2 * np.pi * elapsed / 300.0)
    return altitude, speed


def make_project(
    hours: float = 2.0, rate_hz: float = 100.0, *, clock: bool = False, seed: int = 0
) -> Project:
    """The generated project (not saved). `hours` of samples at `rate_hz`."""
    if not hours > 0:
        raise ValueError(f"The record must last more than 0 hours, got {hours!r}.")
    if not rate_hz > 0:
        raise ValueError(f"The sample rate must be more than 0 Hz, got {rate_hz!r}.")
    n = max(int(round(hours * 3600.0 * rate_hz)), 2)
    rng = np.random.default_rng(seed)
    t = (CLOCK_START_S if clock else 0.0) + np.arange(n, dtype=np.float64) / rate_hz
    elapsed = t - t[0]

    load = load_steps(t, rng) + rng.normal(scale=0.05, size=n)
    moment = 8.0 * np.sin(2 * np.pi * elapsed / 90.0) * np.sin(2 * np.pi * elapsed / 1300.0) ** 2
    moment += rng.normal(scale=0.1, size=n)
    altitude, speed = flight_profile(t)
    drift = np.linspace(0.0, 0.004, n)
    columns: dict[str, np.ndarray] = {TIME: t, LOAD: load, MOMENT: moment}
    for name, (gain_load, gain_moment, offset) in BRIDGE_GAINS.items():
        columns[name] = (
            gain_load * load + gain_moment * moment + offset + drift + rng.normal(scale=1e-3, size=n)
        )
    vibration = sum(
        amplitude * np.sin(2 * np.pi * frequency * elapsed) for frequency, amplitude in VIBRATION_TONES
    )
    columns[VIBRATION] = np.asarray(vibration) + rng.normal(scale=0.2, size=n)
    columns[ALTITUDE] = altitude + rng.normal(scale=2.0, size=n)
    columns[SPEED] = speed + rng.normal(scale=1.0, size=n)
    columns[LOAD_FACTOR] = 1.0 + 0.05 * moment + rng.normal(scale=0.02, size=n)
    columns[NOISE] = rng.normal(size=n)
    gappy = np.sin(2 * np.pi * elapsed / 120.0) + rng.normal(scale=0.05, size=n)
    # Two seconds without data every ten minutes, starting at minute five.
    gap = ((elapsed - 300.0) % 600.0 < 2.0) & (elapsed >= 300.0)
    gappy[gap] = np.nan
    columns[GAPPY] = gappy

    units = {
        TIME: "с",
        LOAD: "кН",
        MOMENT: "кН·м",
        BRIDGE_1: "мВ",
        BRIDGE_2: "мВ",
        VIBRATION: "g",
        ALTITUDE: "м",
        SPEED: "км/ч",
        LOAD_FACTOR: "",
        NOISE: "",
        GAPPY: "",
    }
    project = build_project(
        columns,
        title=f"Тестовый полёт {hours:g} ч, {rate_hz:g} Гц",
        sources=(),
        sample_rate_hz=rate_hz,
        time_column=TIME,
        time_origin=CLOCK_DATE if clock else None,
        clock_time=clock,
        units=units,
    )
    project.add_formula(BRIDGE_SUM, f"{quote_name(BRIDGE_1)} + {quote_name(BRIDGE_2)}")
    project.update_parameter(BRIDGE_SUM, unit="мВ")
    return project


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a generated flight-test project (.gradproj).")
    parser.add_argument("--hours", type=float, default=2.0, help="length of the record in hours (default 2)")
    parser.add_argument("--rate", type=float, default=100.0, help="sample rate in Hz (default 100)")
    parser.add_argument("--out", type=Path, default=Path("flight.gradproj"), help="file to write")
    parser.add_argument("--clock", action="store_true", help="time column as time of day from 09:30:00")
    parser.add_argument("--seed", type=int, default=0, help="random seed (default 0)")
    args = parser.parse_args(argv)
    try:
        project = make_project(args.hours, args.rate, clock=args.clock, seed=args.seed)
    except ValueError as exc:
        parser.error(str(exc))
    out: Path = args.out
    if out.suffix.lower() != fileformat.FILE_SUFFIX:
        out = out.with_name(out.name + fileformat.FILE_SUFFIX)
    fileformat.save(project, out)
    size_mb = out.stat().st_size / 1e6
    columns = len(project.raw_columns) - 1
    print(f"{out}: {project.n_rows} samples x {columns} parameters + 1 formula, {size_mb:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
