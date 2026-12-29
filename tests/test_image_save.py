"""Image save must pass the domain-scoped cookie jar, not GeneratedImage.cookies.

GeneratedImage.cookies is typed dict | Cookies, and Pydantic coerces a Cookies
object to a plain dict. Image.save then rebuilds every cookie under
`.google.com`, leaking gemini.google.com host cookies (OSID, COMPASS) to the
lh3.google.com redirect hop and making the CDN return 403. Passing the
GeminiClient's Cookies jar explicitly preserves each cookie's domain.
"""

import asyncio
import os
import sys
from types import SimpleNamespace

from curl_cffi.requests import Cookies

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from gemini_webapi_mcp import cookies as cookies_mod  # noqa: E402
from gemini_webapi_mcp import image_download as S  # noqa: E402
from gemini_webapi_mcp.settings import IMAGES_DIR  # noqa: E402


class FakeImage:
    def __init__(self):
        self.kwargs = None

    async def save(self, **kwargs):
        self.kwargs = kwargs
        return "/tmp/saved.png"


def test_save_generated_image_passes_domain_scoped_cookie_jar():
    client = SimpleNamespace(cookies=Cookies())
    cookies_mod._apply_cookies(
        client,
        {
            "__Secure-1PSID": "psid",
            "SID": "sid",
            "OSID": "osid",
            "COMPASS": "compass",
        },
    )
    image = FakeImage()

    saved = asyncio.run(S._save_generated_image(image, client, "out.png", True))

    assert saved == "/tmp/saved.png"
    assert image.kwargs["cookies"] is client.cookies
    assert image.kwargs["full_size"] is True
    assert image.kwargs["filename"] == "out.png"
    assert image.kwargs["path"] == str(IMAGES_DIR)
