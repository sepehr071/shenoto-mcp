import json

import httpx
import pytest
from conftest import fixture

pytestmark = pytest.mark.anyio
base = "/service/api/mss/"
slug = fixture("profile")["slug"]


@pytest.mark.parametrize(
    ("kind", "route", "name"),
    [
        ("channel", "podcast_channels", "channels"),
        ("book", "audio_book_albums", "books"),
        ("episode", "podcast_episodes", "episodes"),
    ],
)
async def test_search(client, api, kind, route, name):
    api[base + "search/" + route] = fixture(name)
    result = (await client.call_tool("shn_search", {"kind": kind, "query": "ایران", "limit": 1})).structured_content
    assert result["items"][0]["title"] == fixture(name)["data"][0]["title"]
    assert dict(api.calls[0].url.params) == {"keyword": "ایران", "per_page": "1", "page": "1"}


async def test_reported_page_is_reachable(client, api):
    api[base + "search/podcast_episodes"] = {**fixture("episodes"), "current_page": 1000}
    result = await client.call_tool("shn_search", {"query": "ایران", "kind": "episode", "page": 1000, "limit": 10})
    assert not result.is_error
    assert result.structured_content["page"] == 1000 and api.calls[0].url.params["page"] == "1000"


@pytest.mark.parametrize(("page", "name"), [(2, "episodes"), (1, "books"), (1, "channels")])
async def test_episode_search_rejects_substituted_page_or_type(client, api, page, name):
    api[base + "search/podcast_episodes"] = fixture(name)
    result = await client.call_tool("shn_search", {"query": "ایران", "kind": "episode", "page": page})
    assert result.is_error


async def test_profile_rejects_mismatched_slug_even_when_ids_agree(client, api):
    api[base + "podcast/channel/slug/rahsepar"] = fixture("profile")
    api[base + "podcast/channel/detail/rahsepar"] = fixture("detail")
    assert (await client.call_tool("shn_channel", {"slug": "rahsepar"})).is_error


async def test_feed_rejects_a_foreign_episode(client, api):
    feed = fixture("feed")
    feed["data"].append(fixture("episodes")["data"][0])
    api[base + "podcast/channel/slug/" + slug] = feed
    assert (await client.call_tool("shn_episodes", {"slug": slug})).is_error


async def test_profile_and_feed_accept_handle_case_aliases(client, api):
    api[base + "podcast/channel/slug/" + slug.upper()] = lambda req: httpx.Response(
        200, json=fixture("feed" if req.url.params else "profile")
    )
    api[base + "podcast/channel/detail/" + slug.upper()] = fixture("detail")
    profile = await client.call_tool("shn_channel", {"slug": slug.upper()})
    assert profile.structured_content["title"] == fixture("profile")["title"]
    episodes = await client.call_tool("shn_episodes", {"slug": slug.upper()})
    assert episodes.structured_content["items"][0]["slug"] == slug


async def test_channel(client, api):
    api[base + "podcast/channel/slug/" + slug] = lambda req: httpx.Response(
        200, json=fixture("feed" if req.url.params else "profile")
    )
    api[base + "podcast/channel/detail/" + slug] = fixture("detail")
    data = (await client.call_tool("shn_channel", {"slug": slug})).structured_content
    assert data["subscribers"] == 768 and "اخبار" in data["categories"]
    episodes = (await client.call_tool("shn_episodes", {"slug": slug})).structured_content
    assert episodes["items"][0]["album_id"] == 1843046


def channel_page(**overrides):
    props = {
        "contentType": "podcast",
        "channelSlug": slug,
        "chInfo": fixture("profile"),
        "detail": fixture("detail"),
        **overrides,
    }
    data = json.dumps({"props": {"pageProps": props}})
    return lambda _: httpx.Response(200, text=f'<script id="__NEXT_DATA__" type="application/json">{data}</script>')


@pytest.mark.parametrize(("resource", "status"), [("slug", 404), ("detail", 404), ("detail", 500)])
async def test_channel_page_during_profile_or_detail_failure(client, api, resource, status):
    api[base + "podcast/channel/slug/" + slug] = fixture("profile")
    api[base + f"podcast/channel/{resource}/" + slug] = lambda _: httpx.Response(status)
    api["/channel/podcast/" + slug] = channel_page()
    result = await client.call_tool("shn_channel", {"slug": slug})
    assert not result.is_error, result.content
    data = result.structured_content
    assert data["title"] == "دغدغه ایران" and data["subscribers"] == 768 and "اخبار" in data["categories"]
    assert api.calls[-1].url.path == "/channel/podcast/" + slug


@pytest.mark.parametrize(
    "changes",
    [
        {"contentType": "audio_book"},
        {"channelSlug": "rahsepar"},
        {"chInfo": None},
        {"chInfo": {**fixture("profile"), "slug": ""}},
        {"chInfo": {**fixture("profile"), "slug": "rahsepar"}},
        {"detail": {**fixture("detail"), "id": 51259}},
        {"chInfo": {**fixture("profile"), "id": 51259}, "detail": {**fixture("detail"), "id": 51259}},
    ],
)
async def test_channel_page_refuses_mismatched_metadata(client, api, changes):
    api[base + "podcast/channel/slug/" + slug] = fixture("profile")
    api["/channel/podcast/" + slug] = channel_page(**changes)
    result = await client.call_tool("shn_channel", {"slug": slug})
    assert result.is_error and "channel" in result.content[0].text
    assert len(api.calls) == 3


@pytest.mark.parametrize("status", [403, 429, 503])
async def test_channel_page_skipped_for_access_and_retry_limits(client, api, status):
    api[base + "podcast/channel/slug/" + slug] = lambda _: httpx.Response(status, headers={"Retry-After": "120"})
    assert (await client.call_tool("shn_channel", {"slug": slug})).is_error
    assert len(api.calls) == 1


@pytest.mark.parametrize("value", [None, [], {"slug": "rahsepar"}])
async def test_channel_rejects_bad_profile_without_falling_back(client, api, value):
    api[base + "podcast/channel/slug/" + slug] = lambda _: httpx.Response(200, text=json.dumps(value))
    result = await client.call_tool("shn_channel", {"slug": slug})
    assert result.is_error and "channel" in result.content[0].text
    assert len(api.calls) == 1


async def test_browse_and_book(client, api):
    api[base + "categories"] = fixture("categories")
    api[base + "podcast/channel/category/74"] = fixture("channels")
    api[base + "audio_book/album/77781"] = fixture("book")
    cat = (await client.call_tool("shn_categories", {})).structured_content["categories"][0]
    assert cat["children"][0]["title"] == "کتاب و مقاله"
    assert (await client.call_tool("shn_browse", {"category_id": cat["id"]})).structured_content["items"][0][
        "slug"
    ] == slug
    book = (await client.call_tool("shn_album", {"kind": "book", "album_id": 77781})).structured_content
    assert book["duration"] == "08:05:10" and book["narrator"] == "مبینا چیت سازان"


async def test_rejects_bad_inputs(client, api):
    for arg in ["..", "%2f", "foo/bar", "  "]:
        assert (await client.call_tool("shn_channel", {"slug": arg})).is_error
    assert (await client.call_tool("shn_search", {"query": "  "})).is_error
    assert not api.calls
    api[base + "podcast/album/123"] = fixture("book")
    assert (await client.call_tool("shn_album", {"album_id": 123})).is_error


@pytest.mark.parametrize("absolute", [True, False])
async def test_album_web_metadata_after_api_server_error(client, api, absolute):
    api[base + "audio_book/album/77781"] = lambda _: httpx.Response(500)
    short = "/album/audio_book/77781"
    title_url = short + "/%DA%A9%D8%AA%D8%A7%D8%A8"
    location = ("https://shenoto.com" if absolute else "") + title_url
    api[short] = lambda _: httpx.Response(307, headers={"location": location})
    data = {"props": {"pageProps": {"albumDataa": fixture("book")}}}
    markup = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
    api[short + "/کتاب"] = lambda _: httpx.Response(200, text=markup)
    result = await client.call_tool("shn_album", {"album_id": 77781, "kind": "book"})
    assert not result.is_error, result.content
    assert result.structured_content["duration"] == "08:05:10"
    assert result.structured_content["title"] == fixture("book")["title"]
    assert result.structured_content["source"] == "album_page"
    assert len(api.calls) == 5 and all(r.url.host == "shenoto.com" for r in api.calls)


@pytest.mark.parametrize(
    "location",
    [
        "https://example.org/album/audio_book/77781/title",
        "/album/audio_book/77780/title",
        "/album/audio_book/77781/%2fprivate",
        "/album/audio_book/77781/%252e%252e",
        "/album/audio_book/77781/title?query=1",
        "/album/audio_book/77781/..",
    ],
)
async def test_album_page_rejects_unexpected_canonical_targets(api, client, location):
    api[base + "audio_book/album/77781"] = lambda _: httpx.Response(500)
    api["/album/audio_book/77781"] = lambda _: httpx.Response(307, headers={"location": location})
    assert (await client.call_tool("shn_album", {"album_id": 77781, "kind": "book"})).is_error
    assert len(api.calls) == 4 and all(r.url.host == "shenoto.com" for r in api.calls)


@pytest.mark.parametrize(
    "html",
    [
        "unavailable",
        '<script id="__NEXT_DATA__">{invalid}</script>',
        '<script id="__NEXT_DATA__">{"props":{"pageProps":[]}}</script>',
        '<script id="__NEXT_DATA__">{"props":{"pageProps":{}}}</script>',
        '<script id="__NEXT_DATA__">{"props":{"pageProps":{"albumDataa":{"id":123,"entity_type":"audio_book","title":"wrong"}}}}</script>',
    ],
)
async def test_album_page_malformed_or_wrong_identity(api, client, html):
    api[base + "audio_book/album/77781"] = lambda _: httpx.Response(500)
    api["/album/audio_book/77781"] = lambda _: httpx.Response(200, text=html)
    assert (await client.call_tool("shn_album", {"album_id": 77781, "kind": "book"})).is_error
    assert len(api.calls) == 4


@pytest.mark.parametrize("status", [403, 404, 429, 503])
async def test_album_page_skipped_for_access_and_retry_limits(api, client, status):
    api[base + "audio_book/album/77781"] = lambda _: httpx.Response(status, headers={"Retry-After": "120"})
    assert (await client.call_tool("shn_album", {"album_id": 77781, "kind": "book"})).is_error
    assert len(api.calls) == 1


async def test_album_outage_is_not_reported_as_missing_after_page_404(api, client):
    api[base + "audio_book/album/77781"] = lambda _: httpx.Response(500)
    api["/album/audio_book/77781"] = lambda _: httpx.Response(404)
    result = await client.call_tool("shn_album", {"album_id": 77781, "kind": "book"})
    assert result.is_error and "temporarily unavailable" in result.content[0].text
    assert len(api.calls) == 4
