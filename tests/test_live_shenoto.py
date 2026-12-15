import pytest

pytestmark = [pytest.mark.live, pytest.mark.anyio]


async def test_shows(client):
    async def get(tool, **args):
        r = await client.call_tool("shn_" + tool, args)
        assert not r.is_error, (tool, args, r.content)
        return r.structured_content

    cat = (await get("categories"))["categories"][0]
    assert (await get("browse", category_id=cat["id"], limit=2))["items"]
    channel = (await get("search", query="دغدغه ایران", limit=3))["items"][0]
    profile = await get("channel", slug=channel["slug"])
    assert profile["title"] == channel["title"]
    episodes = await get("episodes", slug=channel["slug"], limit=2)
    assert episodes["items"][0]["album_id"]
    for kind in ("episode", "book"):
        item = (await get("search", query="ایران", kind=kind, limit=2))["items"][0]
        record = await get("album", kind=kind, album_id=item["album_id"])
        assert record["title"] == item["title"] and record["duration"]
