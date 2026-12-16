import pytest

from silent_download.errors import InvalidPathError, InvalidURLError
from silent_download.validators import validate_url, validate_writable_dir


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=abc",
        "https://youtu.be/abc",
        "https://music.youtube.com/watch?v=abc",
    ],
)
def test_valid_urls(url):
    assert validate_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/watch?v=abc",
        "ftp://youtube.com/x",
        "youtube.com",
        "https://youtube.com.evil.com/x",
        "",
    ],
)
def test_invalid_urls(url):
    with pytest.raises(InvalidURLError):
        validate_url(url)


def test_writable_dir(tmp_path):
    assert validate_writable_dir(tmp_path) == tmp_path


def test_missing_dir(tmp_path):
    with pytest.raises(InvalidPathError):
        validate_writable_dir(tmp_path / "nope")
