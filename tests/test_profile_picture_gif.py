from io import BytesIO
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from fleasion.proxy.addons import profile_picture_spoofer as spoofer
from fleasion.utils import paths as app_paths

if TYPE_CHECKING:
    from pathlib import Path


def test_gif_is_served_as_its_first_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_paths, 'APP_CACHE_DIR', tmp_path / 'cache')
    source = tmp_path / 'moving.gif'
    Image.new('RGB', (8, 8), 'red').save(
        source, save_all=True, append_images=[Image.new('RGB', (8, 8), 'blue')]
    )

    still = spoofer.still_picture(source)

    assert still.suffix == '.png'
    with Image.open(still) as image:
        assert image.convert('RGB').getpixel((0, 0)) == (255, 0, 0)


def test_other_pictures_are_left_alone(tmp_path: Path) -> None:
    source = tmp_path / 'picture.png'
    assert spoofer.still_picture(source) is source


@pytest.mark.parametrize(('image_format', 'kept'), [('GIF', True), ('PNG', False)])
def test_link_type_comes_from_the_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, image_format: str, kept: bool
) -> None:
    monkeypatch.setattr(app_paths, 'APP_CACHE_DIR', tmp_path / 'cache')
    buffer = BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buffer, image_format)
    monkeypatch.setattr(spoofer, '_fetch_capped', lambda _url: buffer.getvalue())
    # No extension at all, like an avatar API
    url = 'https://example.com/api/pfp/1/image'

    assert spoofer.prepare_link(url) == ''
    # ruff: ignore[private-member-access]
    assert spoofer._still_path(url).is_file() is kept
