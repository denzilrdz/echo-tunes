"""The Alexa skill: turns voice intents and playback events into AudioPlayer responses."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import weakref
from dataclasses import dataclass
from typing import Any

from echo_tunes import tokens
from echo_tunes.alexa import responses as r
from echo_tunes.cache import BoundedTTLCache
from echo_tunes.history import History
from echo_tunes.metrics import METRICS
from echo_tunes.music.catalog import Catalog, Collection, NotSignedIn, SignInRejected, Track
from echo_tunes.music.resolver import AudioResolver
from echo_tunes.player.state import PlayerState
from echo_tunes.player.store import StateStore

log = logging.getLogger(__name__)

MAX_FAILURES_IN_A_ROW = 3
# Alexa waits ~8 s for an answer; a playlist or mix takes up to two YouTube Music calls.
COLLECTION_BUDGET = 7.0
# An Echo paused this long counts as idle: a song picked on the web starts a new queue there.
IDLE_AFTER = 6 * 3600  # matches the web app and the dashboard's STALE_AFTER
UNDO_SECONDS = 15 * 60  # how long "Undo" after "Play + radio" keeps the old queue
UNDO_DEVICES = 32  # Echos whose old queue is kept for undo at once

HELP = (
    "You can say: play, followed by a song or artist. Or: play radio for, followed by a song. "
    "To search all of YouTube, add: on YouTube. "
    "If you've signed in, say: play my liked songs, play my supermix, "
    "or play my playlist, followed by its name. "
    "While music plays, say next, previous, pause, shuffle, or ask what's playing. "
    "To stop and clear the queue, say: ask my tunes to clear. "
    "After picking a song on the web player, say: ask my tunes to continue."
)
SIGN_IN_REJECTED = (
    "YouTube Music isn't accepting your sign-in right now, so your own music isn't available. "
    "Other songs still play. Run echo tunes doctor on your server to see why."
)
SIGN_IN_FIRST = (
    "To play your own music, sign in to YouTube Music first. Run echo tunes login on your server."
)


@dataclass(frozen=True, slots=True)
class SkillConfig:
    base_url: str
    stream_secret: bytes
    stream_ttl_seconds: int
    radio_length: int
    max_queue: int


class Skill:
    def __init__(
        self,
        cfg: SkillConfig,
        catalog: Catalog,
        resolver: AudioResolver,
        store: StateStore,
        history: History | None = None,
    ) -> None:
        self.cfg = cfg
        self.history = history
        self.catalog = catalog
        self.resolver = resolver
        self.store = store
        # One lock per Echo so its events are handled in order. Weak values: a lock disappears
        # as soon as nothing is waiting on it, so this never grows.
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._background: set[asyncio.Task[None]] = set()
        # "Undo" after "Play + radio" on the web: the songs that were up next, per Echo.
        self._undo: BoundedTTLCache[str, _Undo] = BoundedTTLCache(UNDO_DEVICES, UNDO_SECONDS)

    # --- entry point ------------------------------------------------------------------------
    async def handle(self, envelope: dict[str, Any]) -> r.Response:
        request = envelope.get("request") or {}
        kind = str(request.get("type", ""))
        device = _device_id(envelope)
        async with self._lock_for(device):
            state = self.store.get(device)
            try:
                response = await self._dispatch(kind, request, envelope, state, device)
            finally:
                self.store.put(device, state)
        return response

    async def _dispatch(
        self,
        kind: str,
        request: dict[str, Any],
        envelope: dict[str, Any],
        state: PlayerState,
        device: str,
    ) -> r.Response:
        if kind == "LaunchRequest":
            return r.build(
                "What would you like to play?",
                reprompt="Say play, followed by a song or artist.",
                end_session=False,
            )
        if kind == "IntentRequest":
            return await self._intent(request, envelope, state, device)
        if kind.startswith("AudioPlayer."):
            return await self._audio_event(
                kind.removeprefix("AudioPlayer."), request, state, device
            )
        if kind.startswith("PlaybackController."):
            return await self._button(kind.removeprefix("PlaybackController."), envelope, state)
        if kind == "System.ExceptionEncountered":
            log.warning("Alexa reported an error: %s", (request.get("error") or {}).get("message"))
            return r.empty()
        if kind == "SessionEndedRequest":
            return r.empty()
        log.info("ignoring request type %s", kind)
        return r.empty()

    # --- voice intents ------------------------------------------------------------------------
    async def _intent(
        self, request: dict[str, Any], envelope: dict[str, Any], state: PlayerState, device: str
    ) -> r.Response:
        intent = request.get("intent") or {}
        name = str(intent.get("name", ""))
        query = _slot(intent, "query")
        METRICS.intent(name)

        match name:
            case "PlayIntent" | "PlayRadioIntent" | "SongNameIntent" | "PlayYouTubeIntent":
                query, on_youtube = _youtube_query(query or _slot(intent, "song"))
                if not query:
                    return r.build(
                        "What should I play?", reprompt="Say a song or artist.", end_session=False
                    )
                return await self._start(
                    query,
                    state,
                    device,
                    radio_intro=name == "PlayRadioIntent",
                    youtube=on_youtube or name == "PlayYouTubeIntent",
                )
            case "PlayLikedIntent" | "PlayPlaylistIntent" | "PlayMixIntent":
                return await self._start_collection(name, intent, state)
            case "LikeIntent":
                return await self._like(state)
            case "WhatsPlayingIntent":
                cur = state.current
                return r.build(f"This is {cur.spoken}." if cur else "Nothing is playing.")
            case "AMAZON.PauseIntent" | "AMAZON.CancelIntent":
                # "Cancel" can mean "never mind": it never throws the queue away.
                return r.build(directives=[r.stop()])
            case "AMAZON.StopIntent" if _answering(envelope):
                # "Stop" in reply to a question: just end the conversation.
                return r.build()
            case "AMAZON.StopIntent" | "ClearQueueIntent":
                # A bare "Alexa, stop" arrives as PauseIntent while music plays (Alexa's rule),
                # so these come from "Alexa, ask my tunes to stop / clear".
                return self._clear(envelope, state, device)
            case "AMAZON.ResumeIntent":
                return self._resume(envelope, state, speak=True)
            case "AMAZON.NextIntent":
                return await self._skip(state, forward=True, speak=True)
            case "AMAZON.PreviousIntent":
                return await self._skip(state, forward=False, speak=True)
            case "AMAZON.StartOverIntent" | "AMAZON.RepeatIntent":
                if not state.current:
                    return r.build("Nothing is playing.")
                return r.build(directives=[self._play(state, state.index)])
            case "AMAZON.ShuffleOnIntent" | "AMAZON.ShuffleOffIntent":
                on = name == "AMAZON.ShuffleOnIntent"
                state.set_shuffle(on)
                return r.build(
                    f"Shuffle {'on' if on else 'off'}.", directives=await self._requeue_next(state)
                )
            case "AMAZON.LoopOnIntent" | "AMAZON.LoopOffIntent":
                state.loop = name == "AMAZON.LoopOnIntent"
                return r.build(
                    f"Loop {'on' if state.loop else 'off'}.",
                    directives=await self._requeue_next(state),
                )
            case "AMAZON.HelpIntent":
                return r.build(HELP, reprompt="What would you like to play?", end_session=False)
            case "AMAZON.FallbackIntent":
                return r.build(
                    "Sorry, I didn't get that. Say play, followed by a song or artist.",
                    reprompt="What would you like to play?",
                    end_session=False,
                )
            case _:
                return r.build()

    async def _start(
        self, query: str, state: PlayerState, device: str, *, radio_intro: bool, youtube: bool
    ) -> r.Response:
        service = "YouTube" if youtube else "YouTube Music"
        try:
            if youtube:
                track = await self.catalog.search_video(query)
            else:
                track = await self.catalog.search_song(query)
        except Exception as exc:
            # Only the error's type: yt-dlp's messages can carry YouTube URLs.
            log.warning("%s search failed: %s", service, type(exc).__name__)
            METRICS.youtube_errors.inc()
            return r.build(f"Sorry, I couldn't reach {service}. Please try again.")
        if track is None:
            where = " on YouTube" if youtube else ""
            return r.build(f"Sorry, I couldn't find {query}{where}.")
        self.resolver.warm(track.video_id)  # start fetching the audio link right away
        state.replace([track], self.cfg.max_queue)
        state.failures = 0
        label = "Radio for" if radio_intro else "On YouTube:" if youtube else "Asked for"
        state.source = f'{label} "{query}"'
        state.source_kind = "radio" if radio_intro else "ask"
        # Answer Alexa now (it allows ~8 s); the radio that follows is fetched afterwards.
        self._in_background(self._fill_radio(device, state.rev, track))
        intro = "Starting radio based on" if radio_intro else "Playing"
        where = " from YouTube" if youtube and not radio_intro else ""
        return r.build(f"{intro} {track.spoken}{where}.", directives=[self._play(state, 0)])

    async def _fill_radio(
        self, device: str, rev: int, seed: Track, *, seed_last: bool = False
    ) -> None:
        """Add radio after ``seed``, unless the queue was replaced meanwhile (or, with
        ``seed_last``, the seed is no longer the last song: another pick came after it)."""
        try:
            radio = await self.catalog.radio(seed.video_id, self.cfg.radio_length)
        except Exception as exc:
            log.warning("radio for %s failed: %s", seed.video_id, exc)
            return
        async with self._lock_for(device):
            state = self.store.get(device)
            if state.rev != rev:  # something else was asked for meanwhile
                return
            if seed_last and (not state.tracks or state.tracks[-1].video_id != seed.video_id):
                return
            # The picks before the radio stay in place even with shuffle on.
            state.extend(radio, self.cfg.max_queue, keep_through=seed.video_id)
            self.store.put(device, state)
            self._warm_next(state)

    def _lock_for(self, device: str) -> asyncio.Lock:
        lock = self._locks.get(device)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[device] = lock
        return lock

    async def wait_background(self) -> None:
        """Wait for background work (tests use this)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def _start_collection(
        self, name: str, intent: dict[str, Any], state: PlayerState
    ) -> r.Response:
        """Play liked songs, a playlist or a mix from the signed-in account."""
        wanted = _slot(intent, "playlist") or _slot(intent, "mix", resolved=True)
        if name == "PlayPlaylistIntent" and not wanted:
            return r.build(
                "Which playlist?", reprompt="Say the playlist's name.", end_session=False
            )
        try:
            coll: Collection | None
            # One budget for the whole lookup (finding the playlist, then its songs): each
            # call has its own timeout, but two slow ones would miss Alexa's ~8 s.
            async with asyncio.timeout(COLLECTION_BUDGET):
                if name == "PlayLikedIntent":
                    coll = await self.catalog.liked_songs()
                elif name == "PlayPlaylistIntent":
                    coll = await self.catalog.playlist(wanted)
                else:
                    coll = await self.catalog.mix(wanted or "supermix")
        except SignInRejected:
            return r.build(SIGN_IN_REJECTED)
        except NotSignedIn:
            return r.build(SIGN_IN_FIRST)
        except TimeoutError:
            log.warning("loading %s took too long", name)
            METRICS.youtube_errors.inc()
            return r.build("Sorry, YouTube Music is slow right now. Please try again.")
        except Exception:
            log.exception("loading %s failed", name)
            METRICS.youtube_errors.inc()
            return r.build("Sorry, I couldn't reach YouTube Music. Please try again.")
        if coll is None:
            what = f"a playlist called {wanted}" if name == "PlayPlaylistIntent" else "that mix"
            return r.build(f"Sorry, I couldn't find {what} in your library.")
        if not coll.tracks:
            return r.build(f"{coll.title} has no songs I can play.")
        self.resolver.warm(coll.tracks[0].video_id)
        state.replace(coll.tracks, self.cfg.max_queue)
        state.failures = 0
        state.source = {
            "PlayLikedIntent": "Liked songs",
            "PlayPlaylistIntent": f"Playlist: {coll.title}",
        }.get(name, f"Mix: {coll.title}")
        state.source_kind = "library"
        return r.build(f"Playing {coll.title}.", directives=[self._play(state, 0)])

    async def _like(self, state: PlayerState) -> r.Response:
        cur = state.current
        if cur is None:
            return r.build("Nothing is playing.")
        try:
            await self.catalog.like(cur.video_id)
        except SignInRejected:
            return r.build(SIGN_IN_REJECTED)
        except NotSignedIn:
            return r.build(SIGN_IN_FIRST)
        except Exception:
            log.exception("like failed")
            return r.build("Sorry, I couldn't reach YouTube Music.")
        return r.build(f"Added {cur.title} to your liked songs.")

    def _clear(self, envelope: dict[str, Any], state: PlayerState, device: str) -> r.Response:
        """Stop, and forget what this Echo was playing: its now playing and its queue."""
        cur = state.current
        if cur is not None and state.playing and self.history:
            audio = (envelope.get("context") or {}).get("AudioPlayer") or {}
            offset = state.offset_ms
            if state.index_from_token(audio.get("token")) == state.index:
                offset = int(audio.get("offsetInMilliseconds") or offset)
            self.history.ended(device, cur.video_id, "stopped", offset)
        state.clear()
        state.since = time.time()
        self._undo.pop(device)
        speech = "Stopped, and cleared the queue." if cur is not None else "The queue is empty."
        return r.build(speech, directives=[r.clear_all()])

    def _resume(self, envelope: dict[str, Any], state: PlayerState, *, speak: bool) -> r.Response:
        if not state.current:
            return (
                r.build(
                    "There's nothing to resume. Say play, followed by a song, "
                    "or pick one on the web player first."
                )
                if speak
                else r.empty()
            )
        audio = (envelope.get("context") or {}).get("AudioPlayer") or {}
        index, offset = state.index, state.offset_ms
        picked = state.position_of(state.pending) if state.pending else None
        if picked is not None:
            # "Play now" was picked on the dashboard while paused: resuming plays it.
            index, offset = picked, 0
        elif state.finished:
            # The song already played to its end: go on to the next one, or start it over.
            nxt = state.next_index()
            index, offset = (nxt if nxt is not None else state.index), 0
        elif state.index_from_token(audio.get("token")) == state.index:
            offset = int(audio.get("offsetInMilliseconds") or offset)
        directive = self._play(state, index, offset_ms=offset)
        return r.build(directives=[directive]) if speak else r.only(directive)

    async def _skip(self, state: PlayerState, *, forward: bool, speak: bool) -> r.Response:
        if not state.current:
            return r.build("Nothing is playing.") if speak else r.empty()
        idx = state.next_index() if forward else state.previous_index()
        if idx is None and forward:
            await self._top_up(state)
            idx = state.next_index()
        if idx is None:
            msg = "That's the end of the queue." if forward else "This is the first song."
            return r.build(msg) if speak else r.empty()
        directive = self._play(state, idx)
        if speak:
            return r.build(directives=[directive])
        return r.only(directive)

    async def _requeue_next(self, state: PlayerState) -> list[dict[str, Any]]:
        """Swap the song the Echo has queued next for the new next song.

        The Echo usually asked for its next song (PlaybackNearlyFinished, sent once per song)
        long before the user says "shuffle", so a bare ClearQueue would leave nothing to play
        when the current song ends. REPLACE_ENQUEUED swaps it without touching the current one.
        If nothing is queued yet, nothing is needed: PlaybackNearlyFinished will ask, and get
        the right song (sending one now would queue a song twice).
        """
        if not state.current or not state.enqueued:
            return []
        nxt = state.next_index()
        if nxt is None:
            await self._top_up(state)  # e.g. loop off on the last song: carry on with radio
            nxt = state.next_index()
        if nxt is None:
            state.enqueued = ""
            return [r.clear_enqueued()]
        return [self._play(state, nxt, behavior="REPLACE_ENQUEUED")]

    # --- playback events (no speech allowed) --------------------------------------------------
    async def _audio_event(
        self, event: str, request: dict[str, Any], state: PlayerState, device: str
    ) -> r.Response:
        token = request.get("token")
        idx = state.index_from_token(token)
        offset = int(request.get("offsetInMilliseconds") or 0)
        track = state.tracks[idx] if idx is not None else None
        match event:
            case "PlaybackStarted":
                state.enqueued = ""  # what the Echo had lined up is what's starting now
                jump = self._pending_jump(state, track)
                if jump is not None:
                    return r.only(jump)
                if idx is not None and track is not None:
                    state.index, state.offset_ms, state.failures = idx, 0, 0
                    state.finished = False
                    self._now(state, playing=True, position_ms=offset)
                    # A start part-way through the song is a resume, not a new play.
                    resumed = offset > 0 and bool(
                        self.history and self.history.resumed(device, track.video_id)
                    )
                    if not resumed:
                        METRICS.songs_started.inc()
                        if self.history:
                            self.history.started(device, track, state.source_of(idx))
                        self._in_background(self.catalog.played(track.video_id))
                    self._warm_next(state)
            case "PlaybackStopped":
                if idx is not None and track is not None:
                    state.index = idx
                    state.offset_ms = offset
                    self._now(state, playing=False, position_ms=offset)
                    if self.history:
                        self.history.ended(device, track.video_id, "stopped", offset)
            case "PlaybackFinished":
                if idx is not None and track is not None:
                    self._now(state, playing=False, position_ms=offset)
                    if idx == state.index:
                        state.finished, state.offset_ms = True, 0
                    if self.history:
                        full = track.duration * 1000 if track.duration else None
                        self.history.ended(device, track.video_id, "finished", full or offset)
            case "PlaybackNearlyFinished":
                if idx is None:
                    return r.empty()
                state.index = idx
                nxt = state.next_index()
                if nxt is None:
                    await self._top_up(state)
                    nxt = state.next_index()
                if nxt is not None:
                    directive = self._play(state, nxt, behavior="ENQUEUE", expected_previous=token)
                    return r.only(directive)
            case "PlaybackFailed":
                err = request.get("error") or {}
                log.warning(
                    "Echo could not play %s: %s", token, err.get("message") or err.get("type")
                )
                METRICS.playback_failures.inc()
                if idx is None or track is None:
                    return r.empty()
                playing = request.get("currentPlaybackState") or {}
                still_playing = bool(
                    playing.get("playerActivity") == "PLAYING"
                    and playing.get("token")
                    and playing.get("token") != token
                )
                if not still_playing:  # a queued song failing doesn't stop the playing one
                    self._now(state, playing=False, position_ms=offset)
                if self.history:
                    self.history.ended(device, track.video_id, "failed", offset)
                self.resolver.invalidate(track.video_id)
                if state.pending == track.video_id:
                    state.pending = ""  # a picked song that fails is skipped, not retried
                if state.enqueued == track.video_id:
                    state.enqueued = ""
                state.failures += 1
                if state.failures >= MAX_FAILURES_IN_A_ROW:
                    log.warning("%d songs failed in a row; stopping", state.failures)
                    return r.empty()
                after = self._index_after(state, idx)
                if after is None:
                    await self._top_up(state)
                    after = self._index_after(state, idx)
                if after is None:
                    return r.empty()
                if still_playing:
                    # The song queued *next* failed while another still plays: queue the one
                    # after it instead, without cutting off what's playing.
                    return r.only(self._play(state, after, behavior="REPLACE_ENQUEUED"))
                jump = self._pending_jump(state, None)  # e.g. "skip now" from the dashboard
                if jump is not None:
                    return r.only(jump)
                state.index = idx
                return r.only(self._play(state, after))
        return r.empty()

    async def _button(
        self, command: str, envelope: dict[str, Any], state: PlayerState
    ) -> r.Response:
        match command:
            case "PlayCommandIssued":
                return self._resume(envelope, state, speak=False)
            case "PauseCommandIssued":
                return r.only(r.stop())
            case "NextCommandIssued":
                return await self._skip(state, forward=True, speak=False)
            case "PreviousCommandIssued":
                return await self._skip(state, forward=False, speak=False)
        return r.empty()

    # --- from the dashboard's player ----------------------------------------------------------
    async def dashboard_queue(
        self, device: str, tracks: list[Track], mode: str, source: str
    ) -> dict[str, Any]:
        """Queue songs on an Echo: ``next``, ``queue`` (at the end), ``now`` or ``radio``.

        Alexa only lets a skill change playback in reply to the Echo, so nothing changes this
        instant: the songs play when the current one ends, and ``now`` jumps to the first one
        at the Echo's next playback event (if it had already lined up another song).
        ``radio`` is ``now`` that also swaps everything after the pick for radio based on it
        (``dashboard_undo`` puts the old songs back).

        An idle Echo (cleared, or not heard from for hours) gets a new queue whatever the
        mode: the picks, then radio. "Alexa, ask my tunes to continue" starts it.
        """
        if mode not in ("next", "queue", "now", "radio"):
            raise ValueError("mode must be next, queue, now or radio")
        async with self._lock_for(device):
            state = self.store.get(device)
            if state.current is None or self._idle(state):
                return self._ready(device, state, tracks, source)
            if mode == "radio":
                return self._radio_after(device, state, tracks, source)
            # "next" means right after whatever the Echo plays next: if it has already lined
            # up a song, after that one (or the pick would be skipped when it starts). "now"
            # goes right after the current song and jumps there at the Echo's next event.
            placed = state.insert(
                tracks,
                at_end=mode == "queue",
                max_len=self.cfg.max_queue,
                after_enqueued=mode == "next",
            )
            first = next(iter(t for t in tracks if state.position_of(t.video_id) is not None), None)
            if mode == "now" and first is not None and first != state.current:
                state.pending = first.video_id
            if placed and mode != "queue":
                state.source = source
            self.store.put(device, state)
            self._warm_next(state)
        note = "Plays after the current song." if mode != "queue" else "Added to the end."
        wanted = len({t.video_id for t in tracks})
        if placed < wanted:
            note += f" The queue is full: {placed} of {wanted} songs fit."
        return {"placed": placed, "note": note}

    @staticmethod
    def _idle(state: PlayerState) -> bool:
        """Nothing heard from the Echo for hours: paused long ago, or unplugged mid-song (its
        ``playing`` is stale then). The web app shows it as idle after as long."""
        return time.time() - state.since > IDLE_AFTER

    def _ready(
        self, device: str, state: PlayerState, tracks: list[Track], source: str
    ) -> dict[str, Any]:
        """A new queue on an idle Echo, played from the start by "ask my tunes to continue"."""
        state.replace(tracks, self.cfg.max_queue)
        state.failures = 0
        state.source = source
        state.source_kind = "web"
        state.playing = False
        state.position_ms = 0
        state.since = time.time()
        self._undo.pop(device)
        self.store.put(device, state)
        first = state.current
        if first is not None:
            self.resolver.warm(first.video_id)
            self._in_background(self._fill_radio(device, state.rev, state.tracks[-1]))
        return {
            "placed": len(state.tracks),
            "ready": True,
            "note": "Ready. Say “Alexa, ask my tunes to continue” to start it.",
        }

    def _radio_after(
        self, device: str, state: PlayerState, tracks: list[Track], source: str
    ) -> dict[str, Any]:
        """Play the picks after the current song, then radio based on the last of them,
        instead of what was up next."""
        cur = state.current
        assert cur is not None
        picks = [t for t in tracks if t.video_id != cur.video_id]
        if not picks:
            raise ValueError("That song is already playing.")
        old_pending = state.pending
        removed = state.replace_upcoming(picks, self.cfg.max_queue)
        self._undo.set(device, _Undo(removed, picks[0].video_id, old_pending, state.rev))
        state.pending = picks[0].video_id
        state.source = source
        self.store.put(device, state)
        self._warm_next(state)
        self._in_background(self._fill_radio(device, state.rev, state.tracks[-1], seed_last=True))
        return {
            "placed": len(state.tracks) - state.index - 1,
            "undo": True,
            "note": "Plays after the current song, then radio based on it.",
        }

    async def dashboard_undo(self, device: str) -> str:
        """Put back the songs that were up next before "Play + radio"."""
        async with self._lock_for(device):
            saved = self._undo.get(device)
            state = self.store.get(device)
            cur = state.current
            if saved is None or cur is None:
                raise LookupError("There's nothing to undo.")
            if saved.rev != state.rev:  # a new queue was started since (voice, or a clear)
                self._undo.pop(device)
                raise LookupError("Something else was played since, so there's nothing to undo.")
            self._undo.pop(device)
            head: list[Track] = []
            j = state.position_of(saved.pick)
            if j is not None and state.enqueued == saved.pick and j != state.index:
                # The Echo has already lined up the pick: it plays it whatever we do.
                head = [state.tracks[j]]
            state.replace_upcoming(head + saved.upcoming, self.cfg.max_queue)
            back = saved.pending and state.position_of(saved.pending) is not None
            state.pending = saved.pending if back else ""
            self.store.put(device, state)
            self._warm_next(state)
            return "Put back what was up next."

    async def dashboard_clear(self, device: str) -> list[str]:
        """Forget an Echo's queue from the web; returns the songs the Echo still has (the
        caller may cut their streams). Alexa doesn't let a skill stop an Echo unasked, so
        it finishes what it already has, and its events for those songs are ignored."""
        async with self._lock_for(device):
            state = self.store.get(device)
            held = [state.current.video_id] if state.current else []
            if state.enqueued:
                held.append(state.enqueued)
            playing = state.playing
            state.clear()
            state.since = time.time()
            self._undo.pop(device)
            self.store.put(device, state)
            return held if playing else []

    async def dashboard_skip(self, device: str) -> str | None:
        """Mark the next song to jump to; returns the current song's ID (whose stream the
        caller cuts, so the Echo moves on)."""
        async with self._lock_for(device):
            state = self.store.get(device)
            cur = state.current
            if cur is None:
                return None
            nxt = state.next_index()
            if nxt is None:
                await self._top_up(state)
                nxt = state.next_index()
            if nxt is not None and not state.pending:
                state.pending = state.tracks[nxt].video_id
            self.store.put(device, state)
            return cur.video_id

    def _pending_jump(self, state: PlayerState, started: Track | None) -> dict[str, Any] | None:
        """A song is starting but the dashboard asked for another one: switch to it now."""
        if not state.pending:
            return None
        if started is not None and started.video_id == state.pending:
            state.pending = ""
            return None
        j = state.position_of(state.pending)
        state.pending = ""
        if j is None:
            return None
        return self._play(state, j)

    # --- helpers --------------------------------------------------------------------------------
    def _play(
        self,
        state: PlayerState,
        index: int,
        *,
        behavior: str = "REPLACE_ALL",
        offset_ms: int = 0,
        expected_previous: str | None = None,
    ) -> dict[str, Any]:
        track = state.tracks[index]
        if behavior == "REPLACE_ALL":
            state.index = index
            # Anything played on purpose (voice, buttons, a new queue) beats an older pick,
            # and REPLACE_ALL empties the Echo's own queue.
            state.pending = ""
            state.enqueued = ""
        else:
            state.enqueued = track.video_id
        self.resolver.warm(track.video_id)
        return r.play(
            track,
            url=self.stream_url(track.video_id),
            token=state.token(index),
            behavior=behavior,
            offset_ms=offset_ms,
            expected_previous=expected_previous,
        )

    def stream_url(self, video_id: str, ttl_seconds: int | None = None) -> str:
        t = tokens.make(
            self.cfg.stream_secret, video_id, ttl_seconds or self.cfg.stream_ttl_seconds
        )
        return f"{self.cfg.base_url}/stream/{t}.m4a"

    @staticmethod
    def _now(state: PlayerState, *, playing: bool, position_ms: int) -> None:
        state.playing = playing
        state.position_ms = position_ms
        state.since = time.time()

    def _in_background(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    @staticmethod
    def _index_after(state: PlayerState, idx: int) -> int | None:
        if idx + 1 < len(state.tracks):
            return idx + 1
        return 0 if state.loop and len(state.tracks) > 1 else None

    def _warm_next(self, state: PlayerState) -> None:
        nxt = state.next_index()
        if nxt is not None:
            self.resolver.warm(state.tracks[nxt].video_id)

    async def _top_up(self, state: PlayerState) -> None:
        """Queue ran out: keep the music going with radio based on the current song."""
        if state.loop or not state.current:
            return
        try:
            more = await self.catalog.radio(state.current.video_id, self.cfg.radio_length)
        except Exception as exc:
            log.warning("could not extend the queue: %s", exc)
            return
        state.extend(more, self.cfg.max_queue)


@dataclass(frozen=True, slots=True)
class _Undo:
    upcoming: list[Track]  # what was after the current song
    pick: str  # the song "Play + radio" put next
    pending: str  # the earlier pick it replaced, if any
    rev: int  # the queue it applies to: a newer queue can't be undone into


def _answering(envelope: dict[str, Any]) -> bool:
    """The request answers our question (a conversation is open), not a fresh command."""
    return (envelope.get("session") or {}).get("new") is False


# "... on YouTube": Alexa often hands the whole phrase to the plain play intent's catch-all slot.
_ON_YOUTUBE = re.compile(r"\s*\b(?:on|from|in|using|via|off)\s+(?:the\s+)?you\s?tube\.?$", re.I)


def _youtube_query(query: str) -> tuple[str, bool]:
    """``(query without a trailing "on YouTube", whether it had one)``."""
    stripped = _ON_YOUTUBE.sub("", query).strip()
    return stripped, stripped != query.strip()


def _device_id(envelope: dict[str, Any]) -> str:
    system = (envelope.get("context") or {}).get("System") or {}
    return str((system.get("device") or {}).get("deviceId") or "unknown")


def _slot(intent: dict[str, Any], name: str, *, resolved: bool = False) -> str:
    """A slot's spoken words, or with ``resolved`` the value its synonym maps to.

    E.g. "second mix" is a synonym of "mix 2" in the voice model; only the resolved value
    matches the mix's real title.
    """
    slot = (intent.get("slots") or {}).get(name) or {}
    if resolved:
        for auth in (slot.get("resolutions") or {}).get("resolutionsPerAuthority") or []:
            if (auth.get("status") or {}).get("code") != "ER_SUCCESS_MATCH":
                continue
            for v in auth.get("values") or []:
                value = ((v or {}).get("value") or {}).get("name")
                if value:
                    return str(value).strip()
    return str(slot.get("value") or "").strip()
