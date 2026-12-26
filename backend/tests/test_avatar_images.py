import pytest
from fastapi import HTTPException
from pyvips import GValue, Image

from app.api.profile import clean_image


def color(width, height, rgb):
    return Image.black(width, height).new_from_image(rgb).copy(interpretation="srgb")


@pytest.mark.parametrize("extension", [".jpg", ".png", ".webp"])
def test_avatar_accepts_supported_formats_and_crops_to_center(extension):
    side = color(20, 40, [240, 0, 0])
    source = side.join(color(40, 40, [0, 160, 140]), "horizontal").join(side, "horizontal")
    result = Image.webpload_buffer(clean_image(source.write_to_buffer(extension)))
    assert (result.width, result.height, result.bands) == (256, 256, 3)
    for x in (24, 128, 232):
        assert result(x, 128) == pytest.approx([0, 160, 140], abs=12)


def test_avatar_respects_jpeg_orientation():
    source = color(40, 40, [240, 0, 0]).join(color(40, 40, [0, 0, 240]), "horizontal")
    source.set_type(GValue.gint_type, "orientation", 6)
    result = Image.webpload_buffer(clean_image(source.jpegsave_buffer()))
    assert result(128, 48) == pytest.approx([240, 0, 0], abs=12)
    assert result(128, 208) == pytest.approx([0, 0, 240], abs=12)
    assert "exif-data" not in result.get_fields()


@pytest.mark.parametrize("raw", [b"not an image", b"\x89PNG\r\n\x1a\n", b"GIF89a"])
def test_avatar_rejects_invalid_or_unsupported_data(raw):
    with pytest.raises(HTTPException) as error:
        clean_image(raw)
    assert error.value.status_code == 400


def test_avatar_rejects_images_over_the_pixel_limit():
    raw = Image.black(4001, 4000).pngsave_buffer(bitdepth=1)
    with pytest.raises(HTTPException) as error:
        clean_image(raw)
    assert error.value.status_code == 400


def test_avatar_preserves_very_narrow_aspect_ratio_inputs():
    raw = color(8192, 1, [0, 160, 140]).pngsave_buffer()
    result = Image.webpload_buffer(clean_image(raw))
    assert (result.width, result.height, result.bands) == (256, 256, 3)
    assert result(128, 128) == pytest.approx([0, 160, 140], abs=12)
