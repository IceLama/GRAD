import numpy as np
import pytest

from grad.ui.plots.decimation import (
    FACTOR,
    MIN_BLOCKS,
    RAW_SAMPLES_PER_PIXEL,
    XY_DRAW_ALL,
    MinMaxPyramid,
    is_sorted_time,
    thin_to_pixels,
    time_gaps,
)


def envelope_holds(
    pyramid: MinMaxPyramid, x0: float, x1: float, pixels: int
) -> tuple[np.ndarray, np.ndarray]:
    """The drawn points of `[x0, x1]` reach the smallest and largest sample in that range."""
    xs, ys, _ = pyramid.view(x0, x1, pixels)
    inside = (pyramid.x >= x0) & (pyramid.x <= x1)
    values = pyramid.y[inside]
    values = values[~np.isnan(values)]
    if values.size:
        assert np.nanmin(ys) <= values.min()
        assert np.nanmax(ys) >= values.max()
    return xs, ys


def test_zoomed_in_view_is_the_raw_samples_plus_one_beyond_each_edge() -> None:
    x = np.arange(1000) / 100.0
    y = np.sin(x)
    pyramid = MinMaxPyramid(x, y)
    xs, ys, _ = pyramid.view(2.0, 3.0, 800)
    assert xs[0] == pytest.approx(1.99) and xs[-1] == pytest.approx(3.01)
    np.testing.assert_array_equal(ys, y[199:302])


def test_view_at_both_ends_clamps_to_the_data() -> None:
    x = np.arange(100, dtype=float)
    pyramid = MinMaxPyramid(x, x * 2)
    xs, *_ = pyramid.view(-50.0, 5.0, 500)
    assert xs[0] == 0.0 and xs[-1] == 6.0
    xs, *_ = pyramid.view(95.0, 500.0, 500)
    assert xs[0] == 94.0 and xs[-1] == 99.0
    xs, *_ = pyramid.view(200.0, 300.0, 500)
    assert xs.tolist() == [99.0]


def test_zoomed_out_view_keeps_every_peak_with_few_points() -> None:
    rng = np.random.default_rng(1)
    n = 720_000
    x = np.arange(n) / 100.0
    y = rng.standard_normal(n)
    y[123_457] = 50.0  # one-sample spikes must survive
    y[654_321] = -40.0
    pyramid = MinMaxPyramid(x, y)
    xs, ys = envelope_holds(pyramid, x[0], x[-1], 1500)
    assert ys.max() == 50.0 and ys.min() == -40.0
    assert 2 * 1500 <= len(xs) <= 4 * 1500 + 8
    assert (np.diff(xs) >= 0).all()
    for x0, x1 in [(100.0, 2000.0), (1234.5, 1240.0), (7000.0, 7199.99)]:
        envelope_holds(pyramid, x0, x1, 1500)


def test_levels_cover_ragged_lengths() -> None:
    n = FACTOR**3 * MIN_BLOCKS + 3  # not a multiple of any block size
    x = np.arange(n, dtype=float)
    y = np.arange(n, dtype=float)
    pyramid = MinMaxPyramid(x, y)
    assert [level.block for level in pyramid.levels] == [FACTOR, FACTOR**2, FACTOR**3]
    for level in pyramid.levels:
        assert len(level.x) == len(level.lo) == len(level.hi)
        assert level.hi[-1] == n - 1  # the short last block is not lost
    envelope_holds(pyramid, 0.0, float(n), 10)


def test_nan_gaps_show_only_where_a_whole_block_is_empty() -> None:
    n = 4096
    x = np.arange(n, dtype=float)
    y = np.ones(n)
    y[1000:3000] = np.nan  # a long gap
    y[10] = np.nan  # one missing sample inside a block with values
    pyramid = MinMaxPyramid(x, y)
    xs, ys, connect = pyramid.view(0.0, float(n), 100)
    assert len(xs) < n
    assert np.isnan(ys[(xs > 1100) & (xs < 2900)]).all()
    assert not np.isnan(ys[xs < 900]).any()
    assert not connect[np.isnan(ys)].any()  # a NaN point joins nothing
    assert not connect[:-1][np.isnan(ys[1:])].any()  # and nothing joins it


def test_all_nan_infinite_and_tiny_inputs() -> None:
    n = 2000
    pyramid = MinMaxPyramid(np.arange(n, dtype=float), np.full(n, np.nan))
    assert np.isnan(pyramid.view(0, n, 10)[1]).all()
    assert pyramid.bounds() is None

    y = np.zeros(n)
    y[5] = np.inf
    pyramid = MinMaxPyramid(np.arange(n, dtype=float), y)
    assert np.inf in pyramid.view(0, n, 10)[1]
    assert pyramid.bounds() == (0.0, 0.0)

    empty = MinMaxPyramid(np.array([]), np.array([]))
    assert len(empty) == 0 and empty.levels == ()
    assert empty.view(0.0, 1.0, 100)[0].size == 0
    assert empty.bounds() is None

    one = MinMaxPyramid(np.array([3.0]), np.array([7.0]))
    assert one.view(-1.0, 1.0, 100)[1].tolist() == [7.0]
    assert one.view(5.0, 6.0, 100)[1].tolist() == [7.0]


def test_non_uniform_time_keeps_the_envelope() -> None:
    rng = np.random.default_rng(2)
    n = 100_000
    x = np.cumsum(rng.uniform(0.001, 0.05, n))
    x[50_000:] += 500.0  # a gap left by a cut
    y = rng.standard_normal(n)
    pyramid = MinMaxPyramid(x, y)
    for x0, x1 in [(x[0], x[-1]), (x[49_000], x[51_000]), (x[10], x[20])]:
        envelope_holds(pyramid, x0, x1, 300)


def test_unsorted_time_draws_everything() -> None:
    x = np.array([0.0, 2.0, 1.0, 3.0] * 100)
    pyramid = MinMaxPyramid(x, np.arange(400, dtype=float))
    assert not pyramid.is_sorted and pyramid.levels == ()
    xs, ys, _ = pyramid.view(0.5, 1.5, 10)
    assert len(xs) == 400 and len(ys) == 400


def test_few_samples_per_pixel_stay_raw() -> None:
    n = 10_000
    x = np.arange(n, dtype=float)
    pyramid = MinMaxPyramid(x, x)
    xs, *_ = pyramid.view(0.0, n - 1.0, n // RAW_SAMPLES_PER_PIXEL)
    assert len(xs) == n
    xs, *_ = pyramid.view(0.0, n - 1.0, n // RAW_SAMPLES_PER_PIXEL - 10)
    assert len(xs) < n


def test_shapes_must_match() -> None:
    with pytest.raises(ValueError, match="same length"):
        MinMaxPyramid(np.arange(3.0), np.arange(4.0))


def test_time_gaps_are_steps_well_above_the_typical_one() -> None:
    x = np.array([0.0, 0.1, 0.2, 0.3, 1.3, 1.4, 1.5, 1.7, 1.8])
    assert time_gaps(x).tolist() == [3, 6]  # a 1 s jump, and one missing sample (a double step)
    jitter = np.arange(100) * 0.01 + np.tile([0.0, 0.003], 50)
    assert time_gaps(jitter).size == 0
    assert time_gaps(np.array([0.0, 5.0])).size == 0
    assert time_gaps(np.zeros(10)).size == 0  # repeated time: no typical step
    assert is_sorted_time(np.array([0.0, 0.0, 1.0])) and not is_sorted_time(np.array([0.0, np.nan, 1.0]))


def test_line_breaks_at_a_cut_gap_raw_and_decimated() -> None:
    n = 40_000
    x = np.arange(n) / 100.0
    x[n // 2 :] += 100.0  # what a cut with a gap leaves
    y = np.sin(x)
    pyramid = MinMaxPyramid(x, y)
    assert pyramid.gaps.tolist() == [n // 2 - 1]

    xs, _, connect = pyramid.view(x[n // 2 - 50], x[n // 2 + 50], 1000)  # raw
    assert len(xs) == 103
    broken = np.flatnonzero(~connect[:-1])
    assert broken.tolist() == [int(np.flatnonzero(xs == x[n // 2 - 1])[0])]

    xs, _, connect = pyramid.view(x[0], x[-1], 500)  # decimated
    assert len(xs) < n
    broken = np.flatnonzero(~connect[:-1])
    assert len(broken) == 1
    assert xs[broken[0]] < x[n // 2] <= xs[broken[0] + 1]


def test_given_sorted_flag_and_gaps_are_used() -> None:
    x = np.arange(100, dtype=float)
    pyramid = MinMaxPyramid(x, x, is_sorted=True, gaps=np.array([10]))
    assert pyramid.gaps.tolist() == [10]
    unsorted = MinMaxPyramid(x, x, is_sorted=False, gaps=np.array([10]))
    assert unsorted.gaps.size == 0 and unsorted.levels == ()


# --- XY thinning ----------------------------------------------------------------------------------------


def test_few_xy_points_are_all_drawn_except_empty_ones() -> None:
    x = np.array([0.0, 1.0, np.nan, 2.0, np.inf, 1.0])
    y = np.array([0.0, 1.0, 1.0, np.nan, 1.0, 1.0])
    chosen = thin_to_pixels(x, y, (0.0, 2.0), (0.0, 2.0), (100, 100))
    np.testing.assert_array_equal(chosen.indices, [0, 1, 5])  # duplicates kept while few
    assert chosen.in_view == 3
    assert not chosen.thinned


def test_many_xy_points_keep_one_per_cell_and_every_outlier() -> None:
    rng = np.random.default_rng(1)
    n = 200_000
    x = rng.normal(size=n)
    y = 2.0 * x + rng.normal(scale=0.1, size=n)
    x[123_456], y[123_456] = 0.0, 7.5  # far from the band
    size = (400, 300)
    chosen = thin_to_pixels(x, y, (-5.0, 5.0), (-10.0, 10.0), size)
    assert chosen.thinned
    assert chosen.in_view == int(((np.abs(x) <= 5) & (np.abs(y) <= 10)).sum())
    assert chosen.indices.size < 200 * 150  # at most one per 2 x 2 cell
    assert 123_456 in chosen.indices
    assert np.all(np.diff(chosen.indices) > 0)
    cells = np.floor((x[chosen.indices] + 5.0) / 10.0 * 200) * 150 + np.floor(
        (y[chosen.indices] + 10.0) / 20.0 * 150
    )
    assert np.unique(cells).size == cells.size
    # Every occupied cell keeps a point.
    inside = (np.abs(x) <= 5) & (np.abs(y) <= 10)
    occupied = np.floor((x[inside] + 5.0) / 10.0 * 200) * 150 + np.floor((y[inside] + 10.0) / 20.0 * 150)
    assert np.unique(occupied).size == cells.size


def test_xy_points_outside_the_view_are_not_drawn() -> None:
    x = np.linspace(0.0, 10.0, XY_DRAW_ALL * 3)
    chosen = thin_to_pixels(x, x, (2.0, 3.0), (2.0, 3.0), (500, 500))
    assert chosen.in_view == int(((x >= 2.0) & (x <= 3.0)).sum())
    assert not chosen.thinned
    assert x[chosen.indices].min() >= 2.0 and x[chosen.indices].max() <= 3.0


def test_xy_thinning_of_a_flat_view_and_empty_input() -> None:
    x = np.zeros(XY_DRAW_ALL + 10)
    chosen = thin_to_pixels(x, x, (0.0, 0.0), (0.0, 0.0), (10, 10))
    assert chosen.indices.size == x.size  # nothing to spread over pixels: draw all
    empty = thin_to_pixels(np.empty(0), np.empty(0), (0.0, 1.0), (0.0, 1.0), (10, 10))
    assert empty.indices.size == 0 and empty.in_view == 0
