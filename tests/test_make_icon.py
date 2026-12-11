import struct
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage

import make_icon

ICON_FILE = Path(__file__).resolve().parent.parent / "packaging" / "grad.ico"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def read_ico(data: bytes) -> list[tuple[int, QImage]]:
    """The (declared size, decoded image) of each entry of an `.ico` file."""
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    entries = []
    for i in range(count):
        width, height, colours, _, planes, bits, size, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i
        )
        assert width == height and colours == 0 and planes == 1 and bits == 32
        assert offset + size <= len(data)
        payload = data[offset : offset + size]
        assert payload.startswith(PNG_SIGNATURE)
        image = QImage.fromData(payload, "PNG")  # pyright: ignore[reportArgumentType]
        assert not image.isNull()
        entries.append((width or 256, image))
    return entries


def channels(image: QImage) -> np.ndarray:
    """The (height, width, 4) bytes of an image as ARGB32, as signed integers for differences."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    rows = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    return rows[:, : image.width() * 4].reshape(image.height(), image.width(), 4).astype(np.int16)


def solid(width: int, height: int, colour: QColor) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(colour)
    return image


def framed(width: int, height: int) -> QImage:
    """White picture with a black frame two pixels in that encloses white, like the eye in the logo."""
    image = solid(width, height, QColor("white"))
    for x in range(2, width - 2):
        image.setPixelColor(x, 2, QColor("black"))
        image.setPixelColor(x, height - 3, QColor("black"))
    for y in range(2, height - 2):
        image.setPixelColor(2, y, QColor("black"))
        image.setPixelColor(width - 3, y, QColor("black"))
    return image


def test_clear_background_keeps_enclosed_white() -> None:
    cleared = make_icon.clear_background(framed(12, 9))
    assert cleared.size() == framed(12, 9).size()
    assert cleared.pixelColor(0, 0).alpha() == 0  # outside the frame
    assert cleared.pixelColor(11, 8).alpha() == 0
    assert cleared.pixelColor(2, 2) == QColor("black")  # the frame
    assert cleared.pixelColor(6, 4) == QColor("white")  # enclosed white stays opaque


def test_clear_background_leaves_other_colours() -> None:
    image = solid(4, 3, QColor("blue"))
    cleared = make_icon.clear_background(image)
    assert all(cleared.pixelColor(x, y) == QColor("blue") for x in range(4) for y in range(3))


def test_clear_background_of_an_empty_image() -> None:
    assert make_icon.clear_background(QImage()).isNull()


def test_pad_to_square_centres_the_picture() -> None:
    padded = make_icon.pad_to_square(solid(10, 4, QColor("red")))
    assert (padded.width(), padded.height()) == (10, 10)
    assert padded.pixelColor(0, 0).alpha() == 0
    assert padded.pixelColor(0, 3) == QColor("red")  # rows 3..6 hold the picture
    assert padded.pixelColor(9, 6) == QColor("red")
    assert padded.pixelColor(5, 7).alpha() == 0

    tall = make_icon.pad_to_square(solid(3, 7, QColor("red")))
    assert (tall.width(), tall.height()) == (7, 7)
    assert tall.pixelColor(2, 0) == QColor("red") and tall.pixelColor(1, 0).alpha() == 0


def test_pad_to_square_rejects_an_empty_image() -> None:
    with pytest.raises(ValueError, match="empty"):
        make_icon.pad_to_square(QImage())


def test_ico_holds_every_size_as_png() -> None:
    data = make_icon.ico_bytes(solid(300, 300, QColor("green")), (16, 48, 256))
    entries = read_ico(data)
    assert [size for size, _ in entries] == [16, 48, 256]
    for size, image in entries:
        assert (image.width(), image.height()) == (size, size)
        assert image.pixelColor(size // 2, size // 2) == QColor("green")


@pytest.mark.parametrize(
    ("sizes", "message"),
    [((), "at least one"), ((16, 16), "repeat"), ((0,), "1 to 256"), ((512,), "1 to 256")],
)
def test_ico_rejects_bad_sizes(sizes: tuple[int, ...], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make_icon.ico_bytes(solid(8, 8, QColor("green")), sizes)


def test_ico_needs_a_square_image() -> None:
    with pytest.raises(ValueError, match="square"):
        make_icon.ico_bytes(solid(8, 6, QColor("green")))
    with pytest.raises(ValueError, match="square"):
        make_icon.ico_bytes(QImage())


def test_icon_from_the_logo() -> None:
    entries = read_ico(make_icon.make_icon(make_icon.load_logo()))
    assert [size for size, _ in entries] == list(make_icon.ICON_SIZES)
    _, large = entries[-1]
    assert large.pixelColor(0, 0).alpha() == 0  # the white around the triangle is gone
    assert large.pixelColor(128, 128).alpha() == 255


def test_main_writes_the_icon(tmp_path: Path) -> None:
    logo = tmp_path / "Логотип 1.png"
    assert framed(20, 10).save(str(logo))
    out = tmp_path / "icon.ico"
    assert make_icon.main(["--source", str(logo), "--out", str(out)]) == 0
    assert [size for size, _ in read_ico(out.read_bytes())] == list(make_icon.ICON_SIZES)


def test_main_rejects_an_unreadable_source(tmp_path: Path) -> None:
    source = tmp_path / "logo.png"
    source.write_text("not an image")
    with pytest.raises(SystemExit):
        make_icon.main(["--source", str(source), "--out", str(tmp_path / "icon.ico")])


def test_committed_icon_is_current() -> None:
    # The exe icon must be made from the logo by the tool (run it again after changing the logo).
    entries = read_ico(ICON_FILE.read_bytes())
    assert [size for size, _ in entries] == list(make_icon.ICON_SIZES)
    expected = dict(read_ico(make_icon.make_icon(make_icon.load_logo())))
    for size, image in entries:
        # Qt's smooth scaling may round differently on another CPU, so allow a step or two per channel.
        difference = np.abs(channels(image) - channels(expected[size]))
        assert difference.max() <= 2, size
