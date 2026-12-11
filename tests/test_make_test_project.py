from pathlib import Path

import numpy as np
import pytest

import make_test_project as gen
from grad.core import fileformat
from grad.core.analysis import spectrum
from grad.core.pipeline import compute


def test_small_record_has_every_parameter() -> None:
    project = gen.make_project(hours=0.1, rate_hz=100.0)
    assert project.n_rows == 36_000
    assert project.meta.time_column == gen.TIME
    assert project.meta.sample_rate_hz == 100.0
    assert not project.meta.clock_time and project.meta.time_origin is None
    assert len(project.raw_columns) == 11
    assert project.parameters[gen.LOAD].unit == "кН"
    assert project.parameters[gen.BRIDGE_SUM].unit == "мВ"
    time = project.time()
    assert time[0] == 0.0 and np.allclose(np.diff(time), 0.01)

    working = compute(project)
    assert not working.formula_errors
    np.testing.assert_allclose(
        working.df[gen.BRIDGE_SUM], working.df[gen.BRIDGE_1] + working.df[gen.BRIDGE_2], rtol=0, atol=0
    )
    gappy = working.df[gen.GAPPY].to_numpy()
    assert np.isnan(gappy).sum() == 200  # two seconds at minute five
    assert np.isnan(gappy[30_000:30_200]).all()
    others = working.df.drop(columns=[gen.GAPPY]).to_numpy()
    assert np.isfinite(others).all()


def test_vibration_has_the_known_tones() -> None:
    project = gen.make_project(hours=0.02, rate_hz=100.0)
    working = compute(project)
    result = spectrum(working.df[gen.VIBRATION], working.time, 100.0)
    frequency, amplitude = result.peak()
    assert frequency == pytest.approx(7.5, abs=result.resolution)
    assert amplitude == pytest.approx(0.8, rel=0.05)


def test_clock_time_starts_at_half_past_nine() -> None:
    project = gen.make_project(hours=0.01, rate_hz=50.0, clock=True)
    assert project.meta.clock_time
    assert project.meta.time_origin == gen.CLOCK_DATE
    assert project.time()[0] == 9.5 * 3600
    assert project.n_rows == 1800


def test_same_seed_same_data() -> None:
    first = gen.make_project(hours=0.01, seed=5).raw
    assert first.equals(gen.make_project(hours=0.01, seed=5).raw)
    assert not first.equals(gen.make_project(hours=0.01, seed=6).raw)


@pytest.mark.parametrize(("hours", "rate"), [(0.0, 100.0), (-1.0, 100.0), (1.0, 0.0), (float("nan"), 100.0)])
def test_bad_arguments(hours: float, rate: float) -> None:
    with pytest.raises(ValueError, match="more than 0"):
        gen.make_project(hours=hours, rate_hz=rate)


def test_command_line_writes_a_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "полёт"
    assert gen.main(["--hours", "0.01", "--rate", "20", "--clock", "--out", str(out)]) == 0
    written = tmp_path / "полёт.gradproj"
    loaded = fileformat.load(written)
    assert loaded.n_rows == 720
    assert loaded.meta.clock_time
    assert loaded.raw.equals(gen.make_project(hours=0.01, rate_hz=20.0, clock=True).raw)
    assert "720 samples x 10 parameters" in capsys.readouterr().out

    with pytest.raises(SystemExit):
        gen.main(["--hours", "0", "--out", str(out)])
