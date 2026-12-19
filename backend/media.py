"""Read bounded public web pages and images for claim extraction."""
import asyncio
import base64
import ipaddress
import socket
from html.parser import HTMLParser

import httpx
from fastapi import HTTPException

from config import settings

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PAGE_BYTES = 2 * 1024 * 1024


class HeadlineParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {"h1": [], "title": [], "og:title": []}
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "title") and not self.fields[tag]:
            self.current = tag
        if tag == "meta":
            meta = dict(attrs)
            if meta.get("property") == "og:title" and meta.get("content"):
                self.fields["og:title"] = [meta["content"]]

    def handle_data(self, data):
        if self.current:
            self.fields[self.current].append(data)

    def handle_endtag(self, tag):
        if self.current == tag:
            self.current = None

    def headline(self):
        for field in ("h1", "og:title", "title"):
            text = " ".join("".join(self.fields[field]).split())
            if text:
                return text[:2000]
        return ""


async def _read_public_url(raw_url: str, limit: int) -> bytes:
    url = httpx.URL(raw_url)
    for _ in range(4):
        if (url.scheme not in ("http", "https") or not url.host or url.userinfo
                or url.port is not None):
            raise HTTPException(400, "Use a public HTTP or HTTPS URL on its default port.")

        addresses = await asyncio.get_running_loop().getaddrinfo(
            url.raw_host.decode("ascii"), None, type=socket.SOCK_STREAM,
        )
        ips = [ipaddress.ip_address(info[4][0]) for info in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise HTTPException(400, "Only public web addresses are supported.")

        # Connect to the validated address. Preserve the original TLS and HTTP host.
        ip = next((ip for ip in ips if ip.version == 4), ips[0])
        headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream(
                "GET", url.copy_with(host=str(ip)), headers=headers,
                extensions={"sni_hostname": url.raw_host.decode("ascii")},
            ) as response:
                if response.has_redirect_location:
                    url = url.join(response.headers["location"])
                    continue
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise HTTPException(400, "Unsupported response encoding.")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise HTTPException(413, "Remote content is too large.")
                    data.extend(chunk)
                return bytes(data)
    raise HTTPException(400, "Too many redirects.")


async def download(url: str, limit: int) -> bytes:
    if settings.offline_mode:
        raise HTTPException(400, "Remote inputs are disabled in offline mode.")
    try:
        return await asyncio.wait_for(_read_public_url(url, limit), settings.http_request_timeout_seconds)
    except (ValueError, httpx.InvalidURL) as exc:
        raise HTTPException(400, "Invalid web address.") from exc
    except (httpx.HTTPError, OSError, asyncio.TimeoutError) as exc:
        raise HTTPException(400, "Unable to retrieve the requested URL.") from exc


async def article_claim(url: str) -> str:
    page = await download(url, MAX_PAGE_BYTES)
    parser = HeadlineParser()
    parser.feed(page.decode("utf-8", errors="replace"))
    parser.close()
    headline = parser.headline()
    if not headline:
        raise HTTPException(400, "No headline found. Paste the claim text instead.")
    return headline


async def image_claim(encoded: str | None, url: str | None) -> str:
    if encoded:
        data = encoded.partition(",")[2] if encoded.startswith("data:") else encoded
        if len(data) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
            raise HTTPException(413, "Images must be 10 MiB or smaller.")
        try:
            image = base64.b64decode(data, validate=True)
        except ValueError as exc:
            raise HTTPException(400, "Invalid base64 image.") from exc
        if len(image) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Images must be 10 MiB or smaller.")
    elif url:
        image = await download(url, MAX_IMAGE_BYTES)
    else:
        raise HTTPException(400, "Provide image_base64 or image_url.")

    from image_engine import extract_claim_from_image
    try:
        return await asyncio.to_thread(extract_claim_from_image, image)
    except (ImportError, RuntimeError, OSError) as exc:
        raise HTTPException(503, "Image recognition is unavailable.") from exc
