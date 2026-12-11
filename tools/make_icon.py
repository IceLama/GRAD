"""Make the Windows application icon `packaging/grad.ico` from the GRAD logo.

    uv run python tools/make_icon.py
    uv run python tools/make_icon.py --source path/to/logo.png --out path/to/grad.ico

The logo (`grad/resources/icons/logo.png`) is not square and has a white background. The icon clears the
white area that touches the border (the white inside the drawing stays), pads the picture to a square with
transparency and stores it at the sizes Windows asks for, each as a PNG image inside the `.ico` (as Pillow and
PyInstaller do; Windows reads PNG icon images since Vista). Only Qt and numpy are used, so no new dependency
is needed. Run it again when the logo changes and commit the result.
"""

import argparse
import struct
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import cast

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from scipy import ndimage

#: Sizes stored in the icon, in pixels: what Explorer, the taskbar and title bars use at 100-200 % scale.
ICON_SIZES: tuple[int, ...] = (16, 20, 24, 32, 40, 48, 64, 128, 256)
#: The largest size an `.ico` entry can describe (its width and height are one byte, 0 meaning 256).
MAX_ICON_SIZE = 256
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "packaging" / "grad.ico"

_ICONDIR = struct.Struct("<HHH")  # reserved, type (1 = icon), image count
_ICONDIRENTRY = struct.Struct("<BBBBHHII")  # width, height, colours, reserved, planes, bits, size, offset


def load_logo() -> QImage:
    """The GRAD logo from `grad.resources`."""
    data = resources.files("grad.resources").joinpath("icons", "logo.png").read_bytes()
    # Image formats are passed as str: PySide6 rejects bytes at run time although its stubs ask for bytes.
    image = QImage.fromData(data, "PNG")  # pyright: ignore[reportArgumentType]
    if image.isNull():
        raise ValueError("The GRAD logo is not a readable PNG image.")
    return image


def _pixels(image: QImage) -> np.ndarray:
    """A copy of the pixels of an ARGB32 image as a (height, width) array of 0xAARRGGBB values."""
    rows = np.frombuffer(image.constBits(), dtype=np.uint32).reshape(
        image.height(), image.bytesPerLine() // 4
    )
    return rows[:, : image.width()].copy()


def _image(pixels: np.ndarray) -> QImage:
    """An ARGB32 image from a (height, width) array of 0xAARRGGBB values."""
    height, width = pixels.shape
    data = np.ascontiguousarray(pixels, dtype=np.uint32)
    return QImage(data.tobytes(), width, height, width * 4, QImage.Format.Format_ARGB32).copy()


def clear_background(image: QImage, background: int = 0xFFFFFF) -> QImage:
    """`image` with the pixels of colour `background` (0xRRGGBB) that are connected to its border made
    transparent. Pixels of that colour enclosed by the drawing keep their colour."""
    if image.isNull():
        return QImage(image)
    pixels = _pixels(image.convertToFormat(QImage.Format.Format_ARGB32))
    is_background = (pixels & 0xFFFFFF) == background
    labels, _ = cast("tuple[np.ndarray, int]", ndimage.label(is_background))  # 4-connected regions
    border = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    outside = np.isin(labels, np.unique(border[border > 0]))
    pixels[outside] = 0x00000000
    return _image(pixels)


def pad_to_square(image: QImage) -> QImage:
    """`image` centred on a transparent square canvas whose side is its longer side."""
    if image.isNull():
        raise ValueError("The logo image is empty.")
    side = max(image.width(), image.height())
    canvas = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    painter.drawImage((side - image.width()) // 2, (side - image.height()) // 2, image)
    painter.end()
    return canvas.convertToFormat(QImage.Format.Format_ARGB32)


def _png(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):  # pyright: ignore[reportArgumentType, reportCallIssue] (see load_logo)
        raise ValueError("Qt could not encode the icon image as PNG.")
    buffer.close()
    return bytes(data.data())


def ico_bytes(image: QImage, sizes: Sequence[int] = ICON_SIZES) -> bytes:
    """An `.ico` file holding the square `image` scaled to each of `sizes`, each stored as PNG."""
    if image.isNull() or image.width() != image.height():
        raise ValueError(f"The icon image must be square, not {image.width()}×{image.height()}.")
    if not sizes:
        raise ValueError("An icon needs at least one size.")
    if len(set(sizes)) != len(sizes):
        raise ValueError(f"Icon sizes repeat: {list(sizes)}.")
    bad = [size for size in sizes if not 1 <= size <= MAX_ICON_SIZE]
    if bad:
        raise ValueError(f"Icon sizes must be 1 to {MAX_ICON_SIZE} pixels, not {bad}.")

    source = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    pngs = [
        _png(
            source.scaled(
                size,
                size,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ).convertToFormat(QImage.Format.Format_ARGB32)
        )
        for size in sizes
    ]
    header = _ICONDIR.pack(0, 1, len(sizes))
    offset = _ICONDIR.size + _ICONDIRENTRY.size * len(sizes)
    entries = []
    for size, png in zip(sizes, pngs, strict=True):
        side = 0 if size == MAX_ICON_SIZE else size
        entries.append(_ICONDIRENTRY.pack(side, side, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    return header + b"".join(entries) + b"".join(pngs)


def make_icon(source: QImage, sizes: Sequence[int] = ICON_SIZES) -> bytes:
    """The application icon made from the logo `source`: background cleared, padded to a square."""
    return ico_bytes(pad_to_square(clear_background(source)), sizes)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make the Windows application icon from the GRAD logo.")
    parser.add_argument("--source", type=Path, help="logo image (default: the logo in grad.resources)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"icon file (default: {DEFAULT_OUT})")
    args = parser.parse_args(argv)
    if args.source is None:
        source = load_logo()
    else:
        source = QImage(str(args.source))
        if source.isNull():
            parser.error(f"{args.source} is not a readable image.")
    data = make_icon(source)
    args.out.write_bytes(data)
    print(f"{args.out}: {len(ICON_SIZES)} sizes, {len(data):,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
