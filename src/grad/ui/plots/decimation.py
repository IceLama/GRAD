"""Min/max pyramid: what a time plot draws of a long record at the current zoom.

Drawing every sample of a 2-hour, 100 Hz record on every pan would cost far more than the screen can show.
`MinMaxPyramid` keeps, for blocks of `FACTOR**k` consecutive samples, each block's minimum and maximum; it is
built once per data change. `view` returns raw samples when few are visible, otherwise the coarsest level
that still has at least one block per pixel, merged to one or two blocks per pixel, each drawn as a vertical
stroke from the block's minimum to its maximum at the time of its first sample. Every local minimum and
maximum therefore stays visible. The line is broken at empty values (NaN) and where time jumps (a range cut
out with a gap), so gaps stay visible too.

This is display only: it never changes the data, and readouts (crosshair, statistics) use the full arrays.
Numpy only, no Qt, so it can be tested on its own.
"""

from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

#: Samples per block grow by this factor from one level to the next.
FACTOR = 4
#: Levels stop once they would have fewer blocks than this.
MIN_BLOCKS = 16
#: Raw samples are drawn while at most this many fall on one pixel.
RAW_SAMPLES_PER_PIXEL = 4
#: A time step longer than this many typical (median) steps is a gap, and the line is broken there. One
#: missing sample makes a step of 2; jitter in rounded time stamps stays well below 1.5.
GAP_RATIO = 1.5


@dataclass(frozen=True, slots=True)
class _Level:
    block: int
    """Samples per block."""
    x: np.ndarray
    """Time of each block's first sample (a strided view of the full time axis)."""
    lo: np.ndarray
    hi: np.ndarray
    """Minimum and maximum of each block, NaN ignored; NaN for a block without values."""


def _reduce(values: np.ndarray, block: int, ufunc: np.ufunc) -> np.ndarray:
    """`ufunc` over consecutive groups of `block` values; a short last group is padded with NaN."""
    pad = -len(values) % block
    if pad:
        values = np.concatenate([values, np.full(pad, np.nan)])
    # fmin/fmax ignore NaN unless every value of a group is NaN, and never warn.
    return ufunc.reduce(values.reshape(-1, block), axis=1)


def is_sorted_time(x: np.ndarray) -> bool:
    """True if `x` never decreases (NaN counts as unsorted), so ranges can be found by bisection."""
    return bool(len(x) < 2 or (np.diff(x) >= 0).all())


def time_gaps(x: np.ndarray) -> np.ndarray:
    """Indices `i` of sorted time `x` where the step to `i + 1` is a gap, longer than `GAP_RATIO` median
    steps."""
    if len(x) < 3:
        return np.empty(0, dtype=np.intp)
    steps = np.diff(x)
    typical = float(np.median(steps))
    if not typical > 0:
        return np.empty(0, dtype=np.intp)
    return np.flatnonzero(steps > GAP_RATIO * typical)


class MinMaxPyramid:
    """Levels of block minima and maxima of `y` over `x`, for drawing at any zoom.

    `x` must not decrease (`is_sorted` says whether it does not); otherwise there are no levels and `view`
    returns everything, since a visible range cannot be cut out of unsorted time. NaN in `y` is a gap.
    """

    def __init__(
        self, x: np.ndarray, y: np.ndarray, *, is_sorted: bool | None = None, gaps: np.ndarray | None = None
    ) -> None:
        """`is_sorted` and `gaps`, if given, are `is_sorted_time(x)` and `time_gaps(x)` computed by the
        caller, once for many parameters on the same time axis."""
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        if x.shape != y.shape or x.ndim != 1:
            raise ValueError(f"x and y must be 1-D and the same length, got {x.shape} and {y.shape}.")
        self.x = x
        self.y = y
        self.is_sorted = is_sorted_time(x) if is_sorted is None else is_sorted
        if not self.is_sorted:
            gaps = np.empty(0, dtype=np.intp)
        self.gaps = time_gaps(x) if gaps is None else np.asarray(gaps, dtype=np.intp)
        """Sample indices after which time jumps."""
        levels: list[_Level] = []
        if self.is_sorted:
            lo, hi, block = y, y, 1
            while len(lo) // FACTOR >= MIN_BLOCKS:
                lo = _reduce(lo, FACTOR, np.fmin)
                hi = _reduce(hi, FACTOR, np.fmax)
                block *= FACTOR
                levels.append(_Level(block=block, x=x[::block], lo=lo, hi=hi))
        self.levels: tuple[_Level, ...] = tuple(levels)

    def __len__(self) -> int:
        return len(self.x)

    def view(self, x0: float, x1: float, pixels: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Points to draw for the visible time range `[x0, x1]` on a plot `pixels` wide: `(x, y, connect)`.

        `connect[i]` says whether point `i` is joined to point `i + 1` (False at NaN and at time gaps), as
        pyqtgraph's `connect` array expects. One sample (or block) beyond each edge is included, so the line
        runs to the border of the plot.
        """
        n = len(self.x)
        if not self.is_sorted or n == 0:
            return self.x, self.y, _finite_links(self.y)
        i0 = max(int(np.searchsorted(self.x, x0, side="left")) - 1, 0)
        i1 = min(int(np.searchsorted(self.x, x1, side="right")) + 1, n)
        count = i1 - i0
        pixels = max(int(pixels), 1)
        if count <= RAW_SAMPLES_PER_PIXEL * pixels or not self.levels:
            ys = self.y[i0:i1]
            connect = _finite_links(ys)
            gaps = self.gaps[(self.gaps >= i0) & (self.gaps < i1 - 1)]
            connect[gaps - i0] = False
            return self.x[i0:i1], ys, connect
        level = self.levels[0]
        for candidate in self.levels:
            if count // candidate.block < pixels:
                break
            level = candidate
        j0 = max(i0 // level.block - 1, 0)
        j1 = min(-(-i1 // level.block) + 1, len(level.lo))
        # Merge neighbouring blocks so that 1 to 2 of them fall on a pixel: fewer strokes to paint.
        group = max((j1 - j0) // pixels, 1)
        lo = _reduce(level.lo[j0:j1], group, np.fmin)
        hi = _reduce(level.hi[j0:j1], group, np.fmax)
        xs = np.repeat(level.x[j0:j1:group], 2)
        ys = np.empty(2 * len(lo))
        ys[0::2] = lo
        ys[1::2] = hi
        connect = _finite_links(ys)
        groups = np.unique((self.gaps // level.block - j0) // group)
        groups = groups[(groups >= 0) & (groups < len(lo) - 1)]
        connect[2 * groups + 1] = False  # from the stroke holding the gap to the next one
        return xs, ys, connect

    def bounds(self) -> tuple[float, float] | None:
        """Smallest and largest finite value of `y`, or None if it has none."""
        finite = self.y[np.isfinite(self.y)] if len(self.y) else self.y
        if finite.size == 0:
            return None
        return float(finite.min()), float(finite.max())


def _finite_links(y: np.ndarray) -> np.ndarray:
    """`connect` for `y`: each point joined to the next unless either is NaN or infinite; the last to none."""
    finite = np.isfinite(y)
    connect = finite.copy()
    connect[:-1] &= finite[1:]
    if len(connect):
        connect[-1] = False
    return connect


#: Below this many points in view, an XY plot draws every one.
XY_DRAW_ALL = 20_000


class Thinned(NamedTuple):
    """Points of an XY plot to draw: `indices`, out of `in_view` points inside the view."""

    indices: np.ndarray
    in_view: int

    @property
    def thinned(self) -> bool:
        """True if some points in view are left out because others hide them."""
        return int(self.indices.size) < self.in_view


def thin_to_pixels(
    x: np.ndarray,
    y: np.ndarray,
    x_range: tuple[float, float],
    y_range: tuple[float, float],
    size: tuple[float, float],
    cell: int = 2,
) -> Thinned:
    """The points of an XY plot to draw: those in view, one per `cell` x `cell` pixel square.

    A square with any point in it keeps one (the first), so nothing visible is lost, outliers included; only
    points hidden under others are left out. When few points are in view (`XY_DRAW_ALL`), all of them are
    kept. NaN and infinite points are never drawn. `size` is the view's size in pixels.
    """
    (x0, x1), (y0, y1) = x_range, y_range
    inside = np.isfinite(x) & np.isfinite(y) & (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
    indices = np.flatnonzero(inside)
    if indices.size <= XY_DRAW_ALL or not (x1 > x0 and y1 > y0):
        return Thinned(indices, int(indices.size))
    width, height = max(int(size[0]) // cell, 1), max(int(size[1]) // cell, 1)
    column = np.minimum(((x[indices] - x0) / (x1 - x0) * width).astype(np.int64), width - 1)
    row = np.minimum(((y[indices] - y0) / (y1 - y0) * height).astype(np.int64), height - 1)
    # One pass instead of a sort: writing in reverse leaves each cell holding its first point.
    first = np.full(width * height, -1, dtype=np.int64)
    first[(column * height + row)[::-1]] = indices[::-1]
    return Thinned(np.sort(first[first >= 0]), int(indices.size))
