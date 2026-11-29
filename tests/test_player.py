"""The dashboard's player: parsing YouTube Music answers, browsing, and the guarded actions."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient

from echo_tunes.alexa.skill import Skill
from echo_tunes.dashboard import DashboardDeps, create_dashboard
from echo_tunes.history import History
from echo_tunes.music import browse
from echo_tunes.music.catalog import Track, YTMusicCatalog
from echo_tunes.music.youtube import YouTubeSearch

from .conftest import DEVICE, directives, event, intent, song

SHORT = DEVICE[-12:]
THUMB = [{"url": "https://lh3.googleusercontent.com/a=w120", "width": 120},
         {"url": "https://lh3.googleusercontent.com/a=w544", "width": 544}]  # fmt: skip


# --- parsing --------------------------------------------------------------------------------
def test_parse_each_kind() -> None:
    song_ = browse.parse(
        {
            "resultType": "song",
            "videoId": "3HlzLiCL9Xs",
            "title": "Jaan",
            "duration_seconds": 239,
            "artists": [{"name": "Arijit Singh"}],
            "thumbnails": THUMB,
        }
    )
    assert song_ == browse.Item("song", "3HlzLiCL9Xs", "Jaan", "Arijit Singh", THUMB[1]["url"], 239)
    album = browse.parse(
        {"resultType": "album", "browseId": "MPREb_x1", "title": "A", "year": "2023"}
    )
    assert album is not None and album.kind == "album" and album.subtitle == "2023"
    artist = browse.parse({"resultType": "artist", "artist": "Arijit", "browseId": "UCabc"})
    assert artist is not None and (artist.kind, artist.title) == ("artist", "Arijit")
    chart_artist = browse.parse({"browseId": "UCdef", "title": "Someone", "rank": "1"})
    assert chart_artist is not None and chart_artist.kind == "artist"
    pl = browse.parse(
        {"resultType": "playlist", "browseId": "VLPLabc123", "title": "P", "author": "me"}
    )
    assert pl is not None and (pl.kind, pl.id, pl.subtitle) == ("playlist", "PLabc123", "me")
    home_pl = browse.parse({"playlistId": "RDCLAK5uy_x", "title": "Mix", "description": "d"})
    assert home_pl is not None and home_pl.kind == "playlist"


@pytest.mark.parametrize(
    "raw",
    [
        {"videoId": "../../etc", "title": "x"},
        {"videoId": "3HlzLiCL9Xs", "isAvailable": False},
        {"resultType": "album", "browseId": "MPRE<script>"},
        {"playlistId": "a b c"},
        "not a dict",
    ],
)
def test_parse_drops_bad_items(raw: Any) -> None:
    assert browse.parse(raw) is None


def test_artwork_only_from_googles_image_hosts() -> None:
    assert browse.image([{"url": "https://evil.example/x.jpg", "width": 500}]) is None
    assert browse.image([{"url": "http://i.ytimg.com/vi/x/1.jpg", "width": 500}]) is None
    assert browse.image(THUMB, prefer=300) == THUMB[1]["url"]
    assert browse.image(THUMB, prefer=100) == THUMB[0]["url"]


# --- catalog browsing with a fake ytmusicapi -------------------------------------------------
class FakeYT:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def search(self, q: str, filter: str, limit: int) -> list[dict[str, Any]]:
        self.calls.append(f"search:{filter}")
        return [{"resultType": "song", "videoId": "3HlzLiCL9Xs", "title": q}]

    def get_charts(self, country: str) -> dict[str, Any]:
        self.calls.append(f"charts:{country}")
        return {"videos": [{"playlistId": "PLtop", "title": "Top songs"}],
                "artists": [{"browseId": "UCx", "title": "A", "rank": "1"}]}  # fmt: skip

    def get_mood_categories(self) -> dict[str, Any]:
        return {"Moods & moments": [{"title": "Chill", "params": "ggMPOg1uX1"}, {"title": "x"}]}

    def get_mood_playlists(self, params: str) -> list[dict[str, Any]]:
        return [{"playlistId": "RDCLAK5uy_chill", "title": "Chill"}]

    def get_home(self, limit: int) -> list[dict[str, Any]]:
        return [{"title": "Quick picks", "contents": [{"videoId": "3HlzLiCL9Xs", "title": "s"}]},
                {"title": "Empty", "contents": []}]  # fmt: skip

    def get_playlist(self, pid: str, limit: int) -> dict[str, Any]:
        return {"title": "Top songs", "tracks": [{"videoId": "3HlzLiCL9Xs", "title": "s"}]}

    def get_album(self, bid: str) -> dict[str, Any]:
        return {"title": "Album", "artists": [{"name": "Band"}],
                "tracks": [{"videoId": "3HlzLiCL9Xs", "title": "s", "artists": []}]}  # fmt: skip

    def get_artist(self, cid: str) -> dict[str, Any]:
        return {"name": "Band", "songs": {"results": [{"videoId": "3HlzLiCL9Xs", "title": "s"}]}}

    def get_watch_playlist(self, **kw: Any) -> dict[str, Any]:
        return {"tracks": [{"videoId": "3HlzLiCL9Xs", "title": "radio"}]}


async def test_catalog_browsing_is_parsed_and_cached() -> None:
    yt = FakeYT()
    cat = YTMusicCatalog(yt, signed_in=False)
    first = await cat.search_items("hello", "song")
    again = await cat.search_items("Hello ", "song")
    assert first == again and yt.calls.count("search:songs") == 1
    charts = await cat.charts("in")
    assert charts["playlists"][0].id == "PLtop" and charts["artists"][0].kind == "artist"
    assert "charts:IN" in yt.calls
    await cat.charts("<bad>")
    assert "charts:ZZ" in yt.calls
    moods = await cat.moods()
    assert moods == [
        {"title": "Moods & moments", "categories": [{"title": "Chill", "params": "ggMPOg1uX1"}]}
    ]
    assert (await cat.mood_playlists("ggMPOg1uX1"))[0].id == "RDCLAK5uy_chill"
    assert await cat.mood_playlists("bad params!") == []
    assert [s["title"] for s in await cat.home()] == ["Quick picks"]
    title, tracks = await cat.items_of("album", "MPREb_x1")
    assert title == "Album" and tracks[0].artist == "Band"
    assert (await cat.items_of("artist", "UCx"))[0] == "Band"
    assert (await cat.items_of("playlist", "RDCLAK5uy_chill"))[1][0].title == "radio"
    with pytest.raises(ValueError):
        await cat.items_of("playlist", "../x")


# --- the dashboard API -------------------------------------------------------------------------
async def fake_youtube(query: str, limit: int) -> list[dict[str, Any]]:
    return [{"id": "ytvid000001", "title": f"{query} video", "channel": "Ch", "duration": 61}]


def client(skill: Skill, password: str | None = "pw", **kw: Any) -> TestClient:  # noqa: S107
    if skill.history is None:
        skill.history = History(":memory:", 15)
    deps = DashboardDeps(
        store=skill.store, history=skill.history, signed_in=lambda: False, password=password,
        catalog=YTMusicCatalog(FakeYT(), signed_in=False, youtube=YouTubeSearch(fake_youtube)),
        skill=skill, **kw,
    )  # fmt: skip
    headers = {"Sec-Fetch-Site": "same-origin"}
    if password:
        headers["Authorization"] = (
            "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
        )
    return TestClient(create_dashboard(deps), base_url="http://localhost:8081", headers=headers)


TRACK = {"video_id": "vid00000077", "title": "Picked", "artist": "Someone", "duration": 180}


async def start(skill: Skill) -> str:
    resp = await skill.handle(intent("PlayIntent", "x"))
    await skill.wait_background()
    tok = directives(resp)[0]["audioItem"]["stream"]["token"]
    await skill.handle(event("AudioPlayer.PlaybackStarted", tok))
    return tok


def test_browsing_endpoints(skill: Skill) -> None:
    c = client(skill, password=None)
    assert c.get("/api/search", params={"q": "x", "kind": "album"}).status_code == 200
    videos = c.get("/api/search", params={"q": "x", "kind": "video"}).json()
    assert videos["kind"] == "video"
    assert videos["items"] == [
        {"kind": "song", "id": "ytvid000001", "title": "x video", "subtitle": "Ch",
         "image": None, "duration": 61}
    ]  # fmt: skip
    assert c.get("/api/search", params={"q": "x", "kind": "podcast"}).status_code == 422
    assert c.get("/api/browse/home").json()["sections"][0]["title"] == "Quick picks"
    ex = c.get("/api/browse/explore").json()
    assert ex["charts"][0]["title"] == "Top songs" and ex["moods"]
    assert c.get("/api/browse/tracks", params={"kind": "playlist", "id": "PLtop"}).json()["tracks"]
    assert c.get("/api/browse/library").status_code == 409  # not signed in
    assert c.get("/api/player").json()["actions"] is False  # no password


def test_actions_need_a_password(skill: Skill) -> None:
    c = client(skill, password=None)
    r = c.post("/api/play/stream-link", json={"video_id": "vid00000077"})
    assert r.status_code == 403 and "ECHO_TUNES_DASHBOARD_PASSWORD" in r.text
    assert c.post("/api/history/clear", json={}).status_code == 403


def test_actions_refuse_cross_site_and_forms(skill: Skill) -> None:
    c = client(skill)
    url, body = "/api/play/stream-link", {"video_id": "vid00000077"}
    assert c.post(url, json=body).status_code == 200
    assert c.post(url, json=body, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert c.post(url, json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post(url, json=body, headers={"Origin": "http://localhost:8081"}).status_code == 200
    form = c.post(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert form.status_code == 415
    assert c.get(url).status_code == 405


async def test_play_in_browser_and_history(skill: Skill) -> None:
    c = client(skill)
    link = c.post("/api/play/stream-link", json={"video_id": "vid00000077"}).json()["url"]
    assert link.startswith("https://music.example.com/stream/vid00000077.")
    assert c.post("/api/play/played", json={"track": TRACK}).status_code == 200
    plays = c.get("/api/history").json()["plays"]
    assert plays[0]["title"] == "Picked"
    # Audit: browser plays showed as "Echo ...rowser" and couldn't be filtered.
    assert plays[0]["device"] == "browser" and plays[0]["device_name"] == "Web player"
    assert {"id": "browser", "name": "Web player"} in c.get("/api/devices").json()
    mine = c.get("/api/history", params={"device": "browser"}).json()["plays"]
    assert [p["title"] for p in mine] == ["Picked"]
    assert c.get("/api/stats", params={"device": "browser"}).json()["plays"] == 1
    bad = c.post("/api/play/echo", json={"device": "browser", "mode": "now", "tracks": [TRACK]})
    assert bad.status_code == 404
    assert c.post("/api/history/clear", json={}).json() == {"removed": 1}
    assert c.get("/api/history").json()["plays"] == []


async def test_queue_on_an_echo_and_jump_to_it(skill: Skill) -> None:
    c = client(skill)
    tok = await start(skill)
    nearly = await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok))
    old_next = directives(nearly)[0]["audioItem"]["stream"]["token"]  # already on the Echo
    r = c.post("/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]})
    assert r.status_code == 200 and r.json()["placed"] == 1
    state = skill.store.get(DEVICE)
    assert state.tracks[state.index + 1].video_id == "vid00000077" and state.pending
    # The Echo starts the song it had lined up; the reply switches to the chosen one.
    resp = await skill.handle(event("AudioPlayer.PlaybackStarted", old_next))
    [play] = directives(resp)
    assert play["playBehavior"] == "REPLACE_ALL"
    assert play["audioItem"]["metadata"]["title"] == "Picked"
    resp = await skill.handle(
        event("AudioPlayer.PlaybackStarted", play["audioItem"]["stream"]["token"])
    )
    assert not directives(resp) and not skill.store.get(DEVICE).pending


async def test_queue_next_and_at_the_end(skill: Skill) -> None:
    c = client(skill)
    await start(skill)
    other = {**TRACK, "video_id": "vid00000088", "title": "Last"}
    c.post("/api/play/echo", json={"device": SHORT, "mode": "queue", "tracks": [other]})
    c.post("/api/play/echo", json={"device": SHORT, "mode": "next", "tracks": [TRACK]})
    state = skill.store.get(DEVICE)
    assert state.tracks[1].title == "Picked" and state.tracks[-1].title == "Last"
    assert state.current is not None and state.current.title == "Song 1" and not state.pending
    unknown = c.post("/api/play/echo", json={"device": "nope", "mode": "next", "tracks": [TRACK]})
    assert unknown.status_code == 404
    bad_track = {**TRACK, "video_id": "../../etc/x"}
    bad = c.post("/api/play/echo", json={"device": SHORT, "mode": "next", "tracks": [bad_track]})
    assert bad.status_code == 422


def title(d: dict[str, Any]) -> str:
    return str(d["audioItem"]["metadata"]["title"])


def tok(d: dict[str, Any]) -> str:
    return str(d["audioItem"]["stream"]["token"])


async def test_play_next_after_the_echo_lined_up_a_song_still_plays(skill: Skill) -> None:
    """Audit: "Play next" went before the song the Echo had already queued; when that song
    started, the pick was behind the current position and never played."""
    c = client(skill)
    first = await start(skill)
    nearly = await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first))
    [enq_b] = directives(nearly)
    assert enq_b["playBehavior"] == "ENQUEUE"
    r = c.post("/api/play/echo", json={"device": SHORT, "mode": "next", "tracks": [TRACK]})
    assert r.status_code == 200 and r.json()["placed"] == 1
    await skill.handle(event("AudioPlayer.PlaybackFinished", first))
    started_b = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(enq_b)))
    assert not directives(started_b)
    nearly_b = await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(enq_b)))
    [enq_x] = directives(nearly_b)
    assert enq_x["playBehavior"] == "ENQUEUE" and title(enq_x) == "Picked"


async def test_play_next_before_anything_is_lined_up_goes_right_after(skill: Skill) -> None:
    c = client(skill)
    first = await start(skill)
    c.post("/api/play/echo", json={"device": SHORT, "mode": "next", "tracks": [TRACK]})
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert title(enq) == "Picked"


async def test_old_play_now_pick_does_not_hijack_a_new_voice_request(skill: Skill) -> None:
    """Audit: a "Play now" pick survived "play my liked songs" (and next/previous/start over),
    and the first PlaybackStarted of the new song jumped to the old pick."""
    skill.catalog.signed_in = True  # type: ignore[misc]
    c = client(skill)
    first = await start(skill)
    await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first))
    c.post("/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]})
    resp = await skill.handle(intent("PlayLikedIntent"))
    [play] = directives(resp)
    started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(play)))
    assert not directives(started) and not skill.store.get(DEVICE).pending

    for command in ("AMAZON.NextIntent", "AMAZON.PreviousIntent", "AMAZON.StartOverIntent"):
        c.post("/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]})
        [play] = directives(await skill.handle(intent(command)))
        started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(play)))
        assert not directives(started), command


async def test_resume_plays_a_pick_made_while_paused(skill: Skill) -> None:
    c = client(skill)
    first = await start(skill)
    await skill.handle(intent("AMAZON.PauseIntent"))
    await skill.handle(event("AudioPlayer.PlaybackStopped", first, offsetInMilliseconds=9_000))
    c.post("/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]})
    [play] = directives(await skill.handle(intent("AMAZON.ResumeIntent")))
    assert title(play) == "Picked" and play["audioItem"]["stream"]["offsetInMilliseconds"] == 0


async def test_a_failed_play_now_pick_is_skipped_not_retried(skill: Skill) -> None:
    """Audit: a picked song that failed was jumped to again (pending was still set)."""
    c = client(skill)
    first = await start(skill)
    c.post("/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]})
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert title(enq) == "Picked"
    await skill.handle(event("AudioPlayer.PlaybackFinished", first))
    failed = await skill.handle(
        event("AudioPlayer.PlaybackFailed", tok(enq), error={"type": "MEDIA_ERROR_UNKNOWN"})
    )
    [play] = directives(failed)
    assert title(play) != "Picked"
    assert not skill.store.get(DEVICE).pending


async def test_picks_while_shuffled_keep_the_original_order(skill: Skill) -> None:
    """Audit: a dashboard insert with shuffle on saved the shuffled order as the original, so
    shuffle off no longer restored it."""
    c = client(skill)
    await start(skill)
    original = [t.video_id for t in skill.store.get(DEVICE).tracks]
    await skill.handle(intent("AMAZON.ShuffleOnIntent"))
    c.post("/api/play/echo", json={"device": SHORT, "mode": "next", "tracks": [TRACK]})
    other = {**TRACK, "video_id": "vid00000088", "title": "Last"}
    c.post("/api/play/echo", json={"device": SHORT, "mode": "queue", "tracks": [other]})
    await skill.handle(intent("AMAZON.ShuffleOffIntent"))
    after = [t.video_id for t in skill.store.get(DEVICE).tracks]
    assert after == [original[0], "vid00000077", *original[1:], "vid00000088"]


async def test_adding_to_a_full_queue_reports_what_fit(skill: Skill) -> None:
    """Audit: "Add to end" on a full queue said every song was added after dropping them."""
    c = client(skill)
    await start(skill)
    many = [{**TRACK, "video_id": f"x{i:010d}", "title": f"T{i}"} for i in range(60)]
    r = c.post("/api/play/echo", json={"device": SHORT, "mode": "queue", "tracks": many}).json()
    state = skill.store.get(DEVICE)
    fit = sum(1 for t in state.tracks if t.video_id.startswith("x"))
    assert r["placed"] == fit < 60 and "full" in r["note"]


def picked(video_id: str = "vid00000077", title: str = "Picked") -> Track:
    return Track(video_id, title, "Someone", 180)


async def test_pick_on_a_cleared_echo_then_continue_plays_it_with_radio(skill: Skill) -> None:
    first = await start(skill)
    await skill.handle(intent("ClearQueueIntent"))
    await skill.handle(event("AudioPlayer.PlaybackStopped", first, offsetInMilliseconds=3_000))
    r = await skill.dashboard_queue(DEVICE, [picked()], "next", "Search")
    assert r["ready"] and "continue" in r["note"]
    await skill.wait_background()  # radio based on the pick
    assert skill.catalog.radios[-1] == "vid00000077"  # type: ignore[attr-defined]
    state = skill.store.get(DEVICE)
    assert state.tracks[0].title == "Picked" and len(state.tracks) > 1
    # "Alexa, ask my tunes to continue"
    [play] = directives(await skill.handle(intent("AMAZON.ResumeIntent")))
    assert play["playBehavior"] == "REPLACE_ALL" and title(play) == "Picked"
    assert play["audioItem"]["stream"]["offsetInMilliseconds"] == 0
    await skill.handle(event("AudioPlayer.PlaybackStarted", tok(play)))
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(play))))
    assert enq["playBehavior"] == "ENQUEUE" and title(enq) == state.tracks[1].title


async def test_queue_on_an_echo_that_has_nothing_to_play(skill: Skill) -> None:
    """An Echo with an empty queue (never played, or cleared) takes a pick from the web."""
    from echo_tunes.player.state import PlayerState

    skill.store.put(DEVICE, PlayerState())
    r = client(skill).post(
        "/api/play/echo", json={"device": SHORT, "mode": "now", "tracks": [TRACK]}
    )
    assert r.status_code == 200 and r.json()["ready"]
    assert skill.store.get(DEVICE).tracks[0].title == "Picked"


def age(skill: Skill, hours: float) -> None:
    """Pretend the Echo's last request (and its last playback event) was hours ago."""
    state = skill.store.get(DEVICE)
    state.since -= hours * 3600
    skill.store.put(DEVICE, state)
    skill.store._db.execute("UPDATE players SET updated = updated - ?", (hours * 3600,))


async def test_play_now_on_an_echo_paused_for_hours_starts_a_new_queue(skill: Skill) -> None:
    first = await start(skill)
    await skill.handle(intent("AMAZON.PauseIntent"))
    await skill.handle(event("AudioPlayer.PlaybackStopped", first, offsetInMilliseconds=9_000))
    age(skill, 7)
    r = await skill.dashboard_queue(DEVICE, [picked()], "now", "Search")
    assert r["ready"]
    assert skill.store.get(DEVICE).tracks[0].title == "Picked"
    [play] = directives(await skill.handle(intent("AMAZON.ResumeIntent")))
    assert title(play) == "Picked"


async def test_play_with_radio_replaces_up_next_and_jumps_to_the_pick(skill: Skill) -> None:
    first = await start(skill)
    [old_next] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    r = await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    assert r["undo"]
    await skill.wait_background()
    state = skill.store.get(DEVICE)
    assert state.current is not None and state.current.title == "Song 1"
    assert state.tracks[state.index + 1].title == "Picked"
    assert title(old_next) not in [t.title for t in state.tracks]  # old up next is gone
    assert skill.catalog.radios[-1] == "vid00000077"  # type: ignore[attr-defined]
    # The Echo starts the song it had lined up; the reply switches to the pick.
    [play] = directives(await skill.handle(event("AudioPlayer.PlaybackStarted", tok(old_next))))
    assert play["playBehavior"] == "REPLACE_ALL" and title(play) == "Picked"
    await skill.handle(event("AudioPlayer.PlaybackStarted", tok(play)))
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(play))))
    state = skill.store.get(DEVICE)
    assert title(enq) == state.tracks[state.index + 1].title != title(old_next)


async def test_play_with_radio_before_anything_is_lined_up(skill: Skill) -> None:
    first = await start(skill)
    await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert enq["playBehavior"] == "ENQUEUE" and title(enq) == "Picked"
    started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(enq)))
    assert not directives(started) and not skill.store.get(DEVICE).pending


async def test_undo_play_with_radio_puts_up_next_back(skill: Skill) -> None:
    c = client(skill)
    first = await start(skill)
    before = [t.video_id for t in skill.store.get(DEVICE).tracks]
    await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    await skill.wait_background()
    r = c.post("/api/play/undo", json={"device": SHORT})
    assert r.status_code == 200
    state = skill.store.get(DEVICE)
    assert [t.video_id for t in state.tracks] == before and not state.pending
    # rc.2 on a real server: the songs came back but "Playing from" still named the pick.
    assert state.source == 'Asked for "x"'
    assert c.post("/api/play/undo", json={"device": SHORT}).status_code == 409
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert enq["audioItem"]["stream"]["token"].split(":")[2] == before[1]


async def test_undo_after_the_echo_lined_up_the_pick_keeps_it_next(skill: Skill) -> None:
    first = await start(skill)
    before = [t.video_id for t in skill.store.get(DEVICE).tracks]
    await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert title(enq) == "Picked"
    await skill.dashboard_undo(DEVICE)
    after = [t.video_id for t in skill.store.get(DEVICE).tracks]
    assert after == [before[0], "vid00000077", *before[1:]]
    started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(enq)))
    assert not directives(started)


async def test_undo_after_a_new_voice_queue_is_refused(skill: Skill) -> None:
    """Review: undo within 15 minutes rewrote a queue started by voice after the radio pick."""
    await start(skill)
    await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    await skill.wait_background()
    resp = await skill.handle(intent("PlayIntent", "something else"))
    await skill.wait_background()
    await skill.handle(event("AudioPlayer.PlaybackStarted", tok(directives(resp)[0])))
    before = [t.video_id for t in skill.store.get(DEVICE).tracks]
    r = client(skill).post("/api/play/undo", json={"device": SHORT})
    assert r.status_code == 409 and "nothing to undo" in r.text
    assert [t.video_id for t in skill.store.get(DEVICE).tracks] == before


async def test_play_with_radio_plays_the_pick_next_with_shuffle_on(skill: Skill) -> None:
    """Review: with shuffle on, the radio fill shuffled the pick in with the radio, so the Echo
    got a random song first and then jumped."""
    import random

    first = await start(skill)
    await skill.handle(intent("AMAZON.ShuffleOnIntent"))
    for seed in range(20):
        random.seed(seed)
        await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
        await skill.wait_background()
        state = skill.store.get(DEVICE)
        assert state.tracks[state.index + 1].title == "Picked", seed
        assert len(state.tracks) > state.index + 2, seed  # radio came after it
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert title(enq) == "Picked"


async def test_add_to_queue_on_an_echo_silent_for_hours_starts_a_new_queue(skill: Skill) -> None:
    """Review: the web said "pick a song, then say continue" for an Echo unplugged mid-song,
    but the server put the pick into the old queue (its ``playing`` was stale)."""
    await start(skill)
    assert skill.store.get(DEVICE).playing
    age(skill, 7)
    r = await skill.dashboard_queue(DEVICE, [picked()], "queue", "Search")
    assert r["ready"] and skill.store.get(DEVICE).tracks[0].title == "Picked"


async def test_a_voice_play_on_a_long_idle_echo_is_not_replaced_by_a_web_pick(
    skill: Skill,
) -> None:
    """Review: between "ask my tunes to play X" and X's PlaybackStarted, an Echo idle for
    hours still counted as idle, so a web pick replaced the new queue and the Echo stopped
    after X."""
    first = await start(skill)
    await skill.handle(intent("AMAZON.PauseIntent"))
    await skill.handle(event("AudioPlayer.PlaybackStopped", first, offsetInMilliseconds=9_000))
    age(skill, 7)
    [play] = directives(await skill.handle(intent("PlayIntent", "something else")))
    r = await skill.dashboard_queue(DEVICE, [picked()], "next", "Search")
    assert not r.get("ready")
    started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(play)))
    assert not directives(started)
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(play))))
    assert title(enq) == "Picked"


async def test_a_very_long_song_still_playing_is_not_idle(skill: Skill) -> None:
    """Review: a 10-hour video sends no events while it plays; it isn't idle after 6 hours."""
    await start(skill)
    state = skill.store.get(DEVICE)
    cur = state.tracks[state.index]
    state.tracks[state.index] = Track(cur.video_id, cur.title, cur.artist, 10 * 3600)
    skill.store.put(DEVICE, state)
    age(skill, 7)
    r = await skill.dashboard_queue(DEVICE, [picked()], "next", "Search")
    assert not r.get("ready")
    assert skill.store.get(DEVICE).current == state.tracks[state.index]


async def test_undo_after_the_pick_started_keeps_the_song_the_echo_lined_up(
    skill: Skill,
) -> None:
    """Review: undo after the pick had started removed the radio song the Echo had already
    lined up; that song's events matched nothing and the Echo went quiet after it."""
    first = await start(skill)
    before = [t.video_id for t in skill.store.get(DEVICE).tracks]
    await skill.dashboard_queue(DEVICE, [picked()], "radio", "Radio after Picked")
    await skill.wait_background()
    [enq_p] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    assert title(enq_p) == "Picked"
    await skill.handle(event("AudioPlayer.PlaybackStarted", tok(enq_p)))
    [enq_r] = directives(
        await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(enq_p)))
    )
    radio_song = tok(enq_r).split(":")[2]
    await skill.dashboard_undo(DEVICE)
    after = [t.video_id for t in skill.store.get(DEVICE).tracks]
    assert after[after.index("vid00000077") + 1] == radio_song  # still next
    assert after[after.index(radio_song) + 1 :] == [v for v in before[1:] if v != radio_song]
    # The Echo plays the song it lined up, then carries on with the old up next.
    started = await skill.handle(event("AudioPlayer.PlaybackStarted", tok(enq_r)))
    assert not directives(started)
    [enq] = directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", tok(enq_r))))
    assert tok(enq).split(":")[2] == before[1]


async def test_play_with_radio_and_the_endpoint(skill: Skill) -> None:
    c = client(skill)
    await start(skill)
    playing = skill.store.get(DEVICE).current
    assert playing is not None
    same = {**TRACK, "video_id": playing.video_id, "title": playing.title}
    r = c.post("/api/play/echo", json={"device": SHORT, "mode": "radio", "tracks": [same]})
    assert r.status_code == 422 and "already playing" in r.text
    bad = c.post("/api/play/echo", json={"device": SHORT, "mode": "shuffle", "tracks": [TRACK]})
    assert bad.status_code == 422


async def test_clear_from_the_web(skill: Skill) -> None:
    c = client(skill)
    first = await start(skill)
    r = c.post("/api/play/clear", json={"device": SHORT})
    assert r.status_code == 200 and "finishes what it already has" in r.json()["note"]
    assert skill.store.get(DEVICE).current is None
    # The Echo finishes what it has; nothing more is queued.
    assert not directives(await skill.handle(event("AudioPlayer.PlaybackNearlyFinished", first)))
    again = c.post("/api/play/clear", json={"device": SHORT}).json()
    assert again["note"] == "Cleared."
    assert c.post("/api/play/clear", json={"device": "nope"}).status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "params"),
    [
        ("search", "/api/search", {"q": "x"}),
        ("get_home", "/api/browse/home", {}),
        ("get_charts", "/api/browse/explore", {}),
        ("get_playlist", "/api/browse/tracks", {"kind": "playlist", "id": "PLtop"}),
    ],
)
def test_youtube_errors_become_502(skill: Skill, method: str, path: str, params: dict) -> None:  # type: ignore[type-arg]
    yt = FakeYT()

    def boom(*a: Any, **kw: Any) -> None:
        raise ConnectionError("YouTube Music unreachable")

    setattr(yt, method, boom)
    if skill.history is None:
        skill.history = History(":memory:", 15)
    deps = DashboardDeps(
        store=skill.store, history=skill.history, signed_in=lambda: False,
        catalog=YTMusicCatalog(yt, signed_in=False), skill=skill,
    )  # fmt: skip
    c = TestClient(create_dashboard(deps), base_url="http://localhost:8081")
    r = c.get(path, params=params)
    assert r.status_code == 502 and "didn't answer" in r.text


def test_not_signed_in_and_bad_ids_are_409_and_422(skill: Skill) -> None:
    c = client(skill, password=None)
    assert c.get("/api/browse/tracks", params={"kind": "playlist", "id": "LM"}).status_code == 409
    bad = c.get("/api/browse/tracks", params={"kind": "song", "id": "bad id!"})
    assert bad.status_code == 422


async def test_skip_is_off_unless_enabled(skill: Skill) -> None:
    await start(skill)
    assert client(skill).post("/api/play/skip", json={"device": SHORT}).status_code == 403


async def test_experimental_skip_cuts_the_stream_and_plays_the_next(skill: Skill) -> None:
    from echo_tunes.stream import StreamSlots

    slots = StreamSlots()
    c = client(skill, experimental_skip=True, cut_stream=slots.cut)
    tok = await start(skill)
    key = "vid00000001.123.sig"
    assert slots.acquire(key) is None
    r = c.post("/api/play/skip", json={"device": SHORT}).json()
    assert r["cut"] == 1 and slots.abort_event(key).is_set()
    assert slots.acquire("vid00000001.456.sig") == "cut"  # the Echo's retry is refused
    resp = await skill.handle(
        event("AudioPlayer.PlaybackFailed", tok, error={"type": "MEDIA_ERROR_UNKNOWN"})
    )
    [play] = directives(resp)
    assert (
        play["playBehavior"] == "REPLACE_ALL" and play["audioItem"]["metadata"]["title"] != "Song 1"
    )


def test_queue_insert_keeps_the_current_song() -> None:
    from echo_tunes.player.state import PlayerState

    s = PlayerState()
    s.replace([song(i) for i in range(5)], 10)
    s.index = 2
    s.insert([song(4), song(0), song(2)], at_end=False, max_len=10)
    assert [t.video_id[-1] for t in s.tracks] == ["1", "2", "4", "0", "3"]
    assert s.current == song(2)
    s.insert([song(9)], at_end=True, max_len=5)
    assert len(s.tracks) == 5 and s.current == song(2) and s.tracks[-1] == song(9)


# --- installable app (PWA) -----------------------------------------------------------------
def test_manifest_and_service_worker_follow_the_settings(skill: Skill, tmp_path: Any) -> None:
    c = client(skill, password=None)
    m = c.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    assert m.json()["name"] == "echo-tunes" and m.json()["display"] == "standalone"
    assert any(i.get("purpose") == "maskable" for i in m.json()["icons"])
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    # Audit: any page navigation was cached as the app shell, /api/* and /metrics included.
    assert 'const PAGES = ["/", "/login"]' in sw.text and "PAGES.includes(url.pathname)" in sw.text
    assert "echo-tunes-shell-v2" not in sw.text  # a new cache name drops what v2 stored
    assert c.get("/app-icon.png").status_code == 404
    for icon in ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"):
        assert c.get(f"/static/{icon}").status_code == 200

    png = tmp_path / "mine.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)
    c = client(skill, password=None, app_name="Our <Music>", app_color="#aa3300", app_icon=png)
    m = c.get("/manifest.webmanifest").json()
    assert m["name"] == "Our <Music>"
    assert m["theme_color"] == m["background_color"] == "#0B0B0F"  # the colour only tints
    assert m["icons"][0]["src"] == "/app-icon.png"
    assert c.get("/app-icon.png").content.startswith(b"\x89PNG")
    page = c.get("/").text
    assert "<title>Our &lt;Music&gt;</title>" in page
    assert '<meta name="application-name" content="Our &lt;Music&gt;"' in page
    assert '<meta name="echo-tunes-accent" content="#aa3300"' in page
    assert 'href="/app-icon.png"' in page


def test_manifest_and_head_match_the_app_theme(skill: Skill) -> None:
    """PWA colours: the title bar and splash use the app's background, per colour scheme, not
    the old blue accent (theme_color was ECHO_TUNES_APP_COLOR, background_color #0d1117)."""
    c = client(skill, password=None)
    m = c.get("/manifest.webmanifest").json()
    assert m["theme_color"] == m["background_color"] == "#0B0B0F"
    assert m["id"] == "/" and m["start_url"] == "/#/" and m["scope"] == "/"
    assert m["display"] == "standalone" and m["categories"] == ["music", "entertainment"]
    assert {s["form_factor"] for s in m["screenshots"]} == {"wide", "narrow"}
    for s in m["screenshots"]:
        assert c.get(s["src"]).status_code == 200, s["src"]
    for icon in m["icons"]:
        assert c.get(icon["src"]).status_code == 200, icon["src"]
    assert [s["url"] for s in m["shortcuts"]] == ["/#/search", "/#/devices"]
    page = c.get("/").text
    assert (
        'name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"' in page
    )
    assert '<meta name="theme-color" content="#0B0B0F" media="(prefers-color-scheme: dark)"' in page
    assert (
        '<meta name="theme-color" content="#FAFAFB" media="(prefers-color-scheme: light)"' in page
    )
    assert '<meta name="color-scheme" content="dark light"' in page
    assert 'name="apple-mobile-web-app-status-bar-style" content="black-translucent"' in page
    assert '<link rel="manifest" href="/manifest.webmanifest"' in page
    assert '<meta name="echo-tunes-accent" content=""' in page  # built-in accent by default
