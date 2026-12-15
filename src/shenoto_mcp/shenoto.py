"""Anonymous Shenoto catalog metadata."""

import html
import json
import re
from typing import Annotated, Literal
from urllib.parse import quote

from pydantic import Field

from .http import SITE, ApiError, fetch
from .registry import tool

API = SITE + "/service/api/mss"
Page = Annotated[int, Field(ge=1, le=10000)]
Limit = Annotated[int, Field(ge=1, le=20)]
Slug = Annotated[
    str,
    Field(
        min_length=1,
        max_length=250,
        description="Podcast channel slug from shn_search or shn_browse, e.g. دغدغه-ایران-feed.",
    ),
]


def segment(slug):
    slug = slug.strip()
    if not slug or slug in {".", ".."} or re.search(r"[/\\?#%\x00-\x1f]", slug):
        raise ApiError("Use the channel slug only, without a URL.")
    return quote(slug, safe="")


def description(text):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", text or "")).split())[:1000]


def check_channel(row, slug):
    if not isinstance(row, dict):
        raise ApiError("Shenoto returned an unrecognized channel.")
    handle = row.get("slug")
    if handle and (not isinstance(handle, str) or handle.casefold() != slug.strip().casefold()):
        raise ApiError("Shenoto returned a different channel. Check the slug from shn_search.")


async def public_page(path, kind, failure):
    """The public page may retain metadata during a service outage."""
    try:
        page = await fetch(f"{SITE}/{path}", html=True)
    except ApiError as page_error:
        if failure.status == 500 and page_error.status == 404:
            raise ApiError(f"Shenoto {kind} metadata is temporarily unavailable. Retry later.", 500) from failure
        raise
    match = re.search(r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not match:
        raise ApiError(f"Shenoto {kind} metadata is temporarily unavailable.") from failure
    try:
        props = json.loads(match[1])["props"]["pageProps"]
    except (ValueError, KeyError, TypeError) as err:
        raise ApiError(f"Shenoto returned an unrecognized {kind} page.") from err
    if not isinstance(props, dict):
        raise ApiError(f"Shenoto returned an unrecognized {kind} page.")
    return props


async def listing(path, kind, page, limit, keyword=None, *, channel=None):
    data = await fetch(f"{API}/{path}", {"page": page, "per_page": limit, "keyword": keyword})
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ApiError("Shenoto returned an unexpected listing.")
    if str(data.get("current_page")) != str(page):
        raise ApiError("Shenoto returned a different page. Try an earlier page.")
    entity = "audio_book" if kind == "book" else "podcast"
    expected = "channel" if kind == "channel" else "album"
    items = []
    for row in data["data"][:limit]:
        # Channel feeds omit object_type, while search results include it.
        if row.get("entity_type") != entity or row.get("object_type", expected) != expected:
            raise ApiError("Shenoto returned a different catalog type than requested.")
        if channel:
            check_channel(row, channel)
        if kind == "channel":
            items.append(
                {
                    "title": row["title"],
                    "slug": row["slug"],
                    "episode_count": row.get("album_count"),
                    "url": f"{SITE}/channel/podcast/{segment(row['slug'])}",
                }
            )
        else:
            items.append(
                {
                    "album_id": row["id"],
                    "kind": kind,
                    "title": row["title"],
                    "duration": row.get("duration_detail"),
                    "channel": row.get("channel_title"),
                    "slug": row.get("slug") if kind == "episode" else None,
                }
            )
    return {
        "items": items,
        "total": data.get("total"),
        "page": data.get("current_page"),
        "last_page": data.get("last_page"),
    }


@tool("Search Persian podcasts and audiobooks")
async def shn_search(
    query: Annotated[str, Field(min_length=1, max_length=100, description="Search term, e.g. ایران.")],
    kind: Literal["channel", "episode", "book"] = "channel",
    page: Page = 1,
    limit: Limit = 8,
):
    """Search one Shenoto catalog for channels, episodes or audiobooks by keyword."""
    if not query.strip():
        raise ApiError("Enter a keyword or browse shn_categories.")
    route = {"channel": "podcast_channels", "episode": "podcast_episodes", "book": "audio_book_albums"}[kind]
    return await listing("search/" + route, kind, page, limit, query.strip())


@tool("List podcast categories")
async def shn_categories():
    """Find podcast categories and subcategories with IDs for shn_browse."""
    data = await fetch(f"{API}/categories", {"agent": "shenoto-web"})
    return {
        "categories": [
            {
                "id": x["id"],
                "title": x["title"],
                "children": [{"id": c["id"], "title": c["title"]} for c in x.get("children") or []],
            }
            for x in data["podcast"]
        ]
    }


@tool("Discover shows by category")
async def shn_browse(
    category_id: Annotated[int, Field(ge=1, le=1000000, description="Category ID from shn_categories, e.g. 85.")],
    page: Page = 1,
    limit: Limit = 8,
):
    """List podcast channels for one Shenoto category."""
    return await listing(f"podcast/channel/category/{category_id}", "channel", page, limit)


@tool("Podcast profile and audience")
async def shn_channel(slug: Slug):
    """Return a podcast description, categories, subscribers and listen count."""
    key = segment(slug)
    profile = None
    try:
        profile = await fetch(f"{API}/podcast/channel/slug/{key}")
        check_channel(profile, slug)
        detail = await fetch(f"{API}/podcast/channel/detail/{key}")
    except ApiError as exc:
        # The profile API can briefly report 404 for a channel that is still listed.
        if exc.status not in {404, 500}:
            raise
        data = await public_page(f"channel/podcast/{key}", "channel", exc)
        owner = data.get("chInfo")
        if (
            data.get("contentType") != "podcast"
            or not isinstance(data.get("channelSlug"), str)
            or data["channelSlug"].casefold() != slug.strip().casefold()
            or not isinstance(owner, dict)
            or not owner.get("slug")
            or (profile is not None and owner.get("id") != profile.get("id"))
        ):
            raise ApiError("Shenoto did not identify this podcast channel.") from exc
        check_channel(owner, slug)
        profile, detail = owner, data.get("detail")
    if (
        not profile.get("id")
        or not profile.get("title")
        or not isinstance(detail, dict)
        or profile["id"] != detail.get("id")
    ):
        raise ApiError("Podcast unavailable. Check the channel slug with shn_search.")
    return {
        "title": profile["title"],
        "description": description(detail.get("description")),
        "subscribers": profile.get("subscriber_count"),
        "listens": profile.get("listen_count"),
        "categories": [x["title"] for x in detail.get("categories") or []],
        "url": f"{SITE}/channel/podcast/{key}",
    }


@tool("Podcast episode list")
async def shn_episodes(slug: Slug, page: Page = 1, limit: Limit = 8):
    """List a podcast's episodes with IDs for shn_album."""
    return await listing(f"podcast/channel/slug/{segment(slug)}", "episode", page, limit, channel=slug)


@tool("Episode or audiobook details")
async def shn_album(
    album_id: Annotated[
        int, Field(ge=1, le=2147483647, description="Album ID from search or episode list, e.g. 424537.")
    ],
    kind: Literal["episode", "book"] = "episode",
):
    """Read an episode or audiobook description, duration and contributor credits."""
    entity = "podcast" if kind == "episode" else "audio_book"
    source = "api"
    try:
        row = await fetch(f"{API}/{entity}/album/{album_id}")
    except ApiError as exc:
        if exc.status != 500:
            raise
        data = await public_page(f"album/{entity}/{album_id}", "album", exc)
        if "albumDataa" not in data:
            raise ApiError("Shenoto returned an unrecognized album page.") from exc
        row = data["albumDataa"]
        source = "album_page"
    if (
        not isinstance(row, dict)
        or row.get("id") != album_id
        or row.get("entity_type") != entity
        or not row.get("title")
    ):
        raise ApiError("No matching album. Check its kind and ID with shn_search.")
    url = row.get("canonical_link") or ""
    return {
        "title": row["title"],
        "kind": kind,
        "source": source,
        "channel": row.get("channel_title"),
        "duration": row.get("duration_detail"),
        "description": description(row.get("content")),
        "created_at": row.get("created_at"),
        "writer": row.get("writer"),
        "translator": row.get("translator"),
        "narrator": row.get("narrator"),
        "categories": [x["title"] for x in row.get("categories") or []],
        "url": url if url.startswith(f"{SITE}/album/{entity}/{album_id}/") else None,
    }
