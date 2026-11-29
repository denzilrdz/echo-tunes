# Dashboard and player

A private web app: search and play YouTube Music in your browser or line songs up on an Echo,
see what every Echo is playing, your history and stats. Add it to your phone's home screen and
it works like an app. **[Try the demo](https://denzilrdz.github.io/echo-tunes/demo/)** (sample
data, nothing plays).

<picture>
  <source media="(prefers-color-scheme: light)" srcset="img/player-desktop-light.png" />
  <img src="img/player-desktop-dark.png" alt="The player on a computer: quick picks, your library, the Now Playing panel and the player bar" width="100%" />
</picture>

On a phone the app has four tabs at the bottom, with the mini-player above them; on a
computer they're in a sidebar, with the player bar at the bottom and a Now Playing panel on
the right.

| Page | What you see |
| --- | --- |
| **Home** | Quick picks, your mixes and library (when the server is signed in to YouTube Music), charts, top artists, and moods & genres. A *Finish setup* note appears only if a setup check fails. |
| **Search** | Results as you type, filtered by songs, albums, artists or playlists: a top result, songs, then shelves. The **YouTube** tab searches all of YouTube instead (covers, live sets, talks; live streams are left out). Recent searches are remembered on this device. |
| **Library** | Your playlists, *Liked songs* first (needs `echo-tunes login` on the server). |
| **Devices** | A card for this browser and each Echo: what's playing, the progress, what's next, what each can do, and buttons to play there or make it the favourite. |
| **Server** (⚙ on Home on phones, the sidebar on computers) | **Status** (health, plus copy-ready settings for Uptime Kuma, Prometheus and Home Assistant, see [MONITORING.md](MONITORING.md)), **Stats**, **History** (filter by device, period and song; *Clear history*), **Setup** (the `echo-tunes doctor` checklist and a **Test play** button that plays a song in your browser through YouTube, this server and your public address, exactly like an Echo) and **Settings** (theme, favourite device, install, sign out). |

Tap the mini-player (or swipe it up) for **Now Playing**: big artwork, the colours of the cover,
the controls, and *Up next*. Every song row has a ⋯ menu (right-click works too): play now,
play next, add to the queue, start a radio, go to the artist.

<picture>
  <source media="(prefers-color-scheme: light)" srcset="img/history-light.png" />
  <img src="img/history-dark.png" alt="History tab: every song played, when, on which Echo, why, and how long it was listened to" width="100%" />
</picture>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="img/stats-light.png" />
  <img src="img/stats-dark.png" alt="Stats tab: plays, listening time, plays per day, top songs and top artists" width="100%" />
</picture>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="img/setup-light.png" />
  <img src="img/setup-dark.png" alt="Setup tab: the setup checklist and the Test play button" width="100%" />
</picture>

## Where music plays

**Your favourite device.** The first time you open the app it asks *Where should music play?*:
this phone (or browser) or one of your Echos. That choice is your favourite: it's selected
every time you open the app on that device, and shown at all times on the mini-player
(*Playing on Living room*). Tap it to switch for now, or tap the ☆ in that list (or Devices,
or Settings) to change the favourite. It's remembered in the browser, so each phone can have
its own.

**This phone / this browser.** The song streams from your server through your public address,
like on an Echo. When the queue runs out, a radio of similar songs keeps it going. Media keys
and your phone's lock screen control it. Songs played here appear in the history and stats as
*Web player*.

**Play on: an Echo.** Alexa only lets a skill change what an Echo plays when the Echo checks in
(when a song starts or is about to end); a web page can't push to it. So:

Buttons say so: on an Echo, *Play* reads **Play next**, and the toast tells you when it plays
("Queued on Living room · plays after 'Song X'"). Pause and previous are shown but turned off,
with the reason ("Say 'Alexa, pause'").

| Action | On an Echo |
| --- | --- |
| **▶ Play next** | Plays after the current song. If the Echo had already lined up its next song, it switches as soon as that one starts. If the Echo is paused, saying "resume" plays it. A newer voice request wins over it. |
| **Next** | After whatever the Echo plays next: right after the current song, or after the song the Echo has already lined up. |
| **+** (Add to queue) | At the end of the queue. |
| **📻 Play next + radio** (the radio button on every song row) | Plays the song after the current one, then a radio based on it, **instead of** what was up next. The toast has **Undo** (for 15 minutes), which puts the old up next back. |

**An idle Echo** (cleared, or paused for more than six hours) gets a new queue instead: the song
you pick, then a radio based on it. A web page can't wake an Echo, so the toast says how to start
it: *"Alexa, ask my tunes to continue"*. The Echo has to have played echo-tunes once (by voice)
to be listed. Pause, resume and previous stay with your voice and the Echo's buttons.

**Clear** (in Now Playing) forgets an Echo's now playing and queue, like *"Alexa, ask my tunes
to clear"*. Alexa doesn't let a skill stop an Echo unasked, so it finishes the song it has and
then stops (with skip now turned on, it stops in a moment).

**Skip now (experimental).** With `ECHO_TUNES_EXPERIMENTAL_SKIP=true`, the ⏭ button on an Echo
cuts the current song's audio stream, so the Echo gives up on it and plays the next. It only
works while the Echo is still downloading the song (Echos often fetch a whole song early), so
it may do nothing; it's off by default.

**Actions need a password.** Browsing works on any private network, but anything that changes
something (play, queue, skip, the setup page's test play, clear history) only works when
`ECHO_TUNES_DASHBOARD_PASSWORD` is set. It's then a JSON request from the dashboard's own page (other websites can't trigger
it).

**Sign in once per device.** With a password set, the dashboard shows a sign-in page; after
that the phone, browser or installed app stays signed in for 180 days, or until you sign out
with `ECHO_TUNES_DASHBOARD_SESSION_DAYS=0`. Wrong passwords are answered one at a time, a
second each, so guessing is slow. *Sign out* ends that device's session on the server too (a
copied cookie stops working); `POST /api/logout/all` signs every device out, and so does
changing the password. Lowering `ECHO_TUNES_DASHBOARD_SESSION_DAYS` also shortens sessions
already signed in. Sessions are kept in `sessions.json` (at most 100) and signed with
`session.key`, both in the data folder.

**Scripts and monitors** use `ECHO_TUNES_DASHBOARD_API_TOKEN` (recommended: a long random
value, e.g. `openssl rand -hex 32`, sent as `Authorization: Bearer <token>`). It skips the
password checks, so a flood of wrong passwords on your network can't make your monitors fail.
HTTP Basic auth with the password (`curl -u admin:PASSWORD`) still works. See
[MONITORING.md](MONITORING.md).

## Install it as an app

The dashboard is a progressive web app. Open it over **HTTPS** (browsers only install apps from
secure addresses, e.g. Tailscale Serve, Caddy with a LAN certificate, or `localhost`), then:

- **Android (Chrome):** menu → *Install app* (or *Add to Home screen*).
- **iPhone/iPad (Safari):** Share → *Add to Home Screen*.
- **Desktop (Chrome, Edge):** the install icon in the address bar.

**Phones need your home network's DNS.** If the dashboard's name resolves to the server only
through your network's DNS, a phone or browser with its own "secure DNS" / "Private DNS"
(Chrome's *Use secure DNS* with a fixed provider, Android *Private DNS*, iCloud Private Relay)
gets the public address instead and can't reach the app: it then shows *Can't reach your
echo-tunes server* with what to change. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md#the-dashboard-says-it-cant-reach-the-server).

It opens full screen with its own icon, and follows the phone's light or dark mode (or the
choice in Settings). Change how it looks without touching code:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ECHO_TUNES_APP_NAME` | `echo-tunes` | Name under the icon and in the title bar. |
| `ECHO_TUNES_APP_COLOR` | (violet) | Accent colour (`#rrggbb`) for buttons and highlights. The title bar and splash screen always use the app's background, so they match the light and dark themes. |
| `ECHO_TUNES_APP_ICON` | (built in) | Path to your own square PNG (512×512 or larger, under 2 MB), e.g. `/data/icon.png`. |

## Sign in with Google

Besides the password, you can let chosen Google accounts sign in:

```bash
ECHO_TUNES_DASHBOARD_PASSWORD=...                       # still needed, and still works
ECHO_TUNES_DASHBOARD_GOOGLE_EMAILS=you@gmail.com,partner@gmail.com
```

The sign-in page then shows **Sign in with Google**. It gives you a short code; open
`google.com/device` on your phone, enter it and pick your account. The page signs in by itself
once you approve it, and the device stays signed in like it does with the password.

- It uses the **OAuth client you created for [`echo-tunes login`](GOOGLE_SIGN_IN.md)**
  (or `ECHO_TUNES_GOOGLE_CLIENT_ID`/`_SECRET`). Nothing else to set up in Google Cloud.
- It works on a **LAN address over plain HTTP** (`http://<the server's LAN IP>:8081`). Google's usual
  "redirect back to the site" sign-in only allows HTTPS addresses with a public domain name,
  which a private dashboard doesn't have; this kind of sign-in has no redirect.
- Only the accounts listed get in. echo-tunes asks Google only for the account's email address
  and keeps none of Google's tokens.
- Only approve a code you started yourself: whoever started the sign-in gets the session (the
  page says so too). Each code expires after 10 minutes. At most 8 sign-ins wait at once and
  10 can start a minute, for everyone together: someone on your network could keep Google
  sign-in busy that way (never get in), and the password still works.
- **Taking an email off the list signs that account out** everywhere (after a restart, like any
  setting change). Removing the setting altogether signs out every Google sign-in; password
  sign-ins stay.
- Google keeps at most 100 sign-in tokens per account for one OAuth client and drops the oldest
  beyond that, so after very many dashboard sign-ins with the account you use for YouTube
  Music, run `echo-tunes login` again if your library stops loading.

## Safety

It only answers to IP addresses, `localhost`, your public URL's name and names listed in
`ECHO_TUNES_DASHBOARD_HOSTS`, and refuses background requests from other websites. That stops
a malicious web page from reading it through your browser (DNS rebinding).

## Where it is

It runs on a **second port, 8081**, separate from the public port 8080 that Amazon and your Echo
use. Your HTTPS tunnel or reverse proxy only forwards the public port, so the dashboard stays
private as long as you don't publish 8081 to the internet yourself.

| Setup | Open the dashboard at |
| --- | --- |
| Plain `compose.yaml` | `http://localhost:8081` on the server (or `ssh -L 8081:localhost:8081 server` and open it on your computer) |
| [Tailscale Funnel example](../examples/tailscale-funnel) | `https://echo-tunes.<your-tailnet>.ts.net:8443`, **from your tailnet only** (Tailscale Serve, not Funnel) |
| [Cloudflare Tunnel](../examples/cloudflare-tunnel) / [Caddy](../examples/caddy) | `http://localhost:8081` on the server or over SSH; don't add a public hostname for it |

> [!WARNING]
> Never route port 8081 through Funnel, a Cloudflare public hostname or a public reverse proxy
> without a password: it shows what you listen to. If you need it on a shared network, set
> `ECHO_TUNES_DASHBOARD_PASSWORD` (browsers then get a sign-in page; it applies to `/metrics`
> and the JSON API too).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `ECHO_TUNES_DASHBOARD_PORT` | `8081` | Port of the dashboard, `/metrics` and the JSON API. `0` turns it off. |
| `ECHO_TUNES_DASHBOARD_HOST` | `127.0.0.1` (`0.0.0.0` in the Docker image) | Address it listens on. The image listens on all interfaces so the port can be published; publish it privately. |
| `ECHO_TUNES_DASHBOARD_HOSTS` | (none) | Extra host names you open it by, comma-separated (e.g. `music-dash.lan`). IP addresses, `localhost` and your public URL's name always work; other names are refused. |
| `ECHO_TUNES_DASHBOARD_PASSWORD` | (none) | Password: sign-in page for browsers, HTTP Basic (user `admin`) for scripts. Needed for the player's actions. |
| `ECHO_TUNES_DASHBOARD_GOOGLE_EMAILS` | (none) | Google accounts that may also sign in, comma-separated (see [Sign in with Google](#sign-in-with-google)). Needs the password. |
| `ECHO_TUNES_DASHBOARD_SESSION_DAYS` | `180` | How long a device stays signed in. `0` = until you sign out or change the password. |
| `ECHO_TUNES_DASHBOARD_API_TOKEN` | (none) | Bearer token for monitors and scripts (at least 32 characters). Skips the password checks. |
| `ECHO_TUNES_HISTORY_DAYS` | `15` | Days of play history to keep. `0` keeps none (and deletes what's there). |
| `ECHO_TUNES_DEVICE_NAMES` | (none) | Friendly names, e.g. `LIVINGROOM01=Living room,K1TCHEN0ECHO=Kitchen`. |
| `ECHO_TUNES_EXPERIMENTAL_SKIP` | `false` | Let the player try to skip the song playing on an Echo (see [Where music plays](#where-music-plays)). |

### Naming your Echos

Alexa only tells a skill a long, random device ID. The dashboard shows its last 12 characters
(for example *Echo …NGROOM01*). Copy that from the Devices page or the History device filter and
set `ECHO_TUNES_DEVICE_NAMES=LIVINGROOM01=Living room`, then restart.

## History and privacy

- Stored in `history.sqlite3` in the data folder: song, artist, which Echo, when, why, how long.
- Rows older than `ECHO_TUNES_HISTORY_DAYS` are deleted automatically (checked hourly and at
  start), so the file stays small: about 1 KB per song played.
- **Clear history** (History tab, needs the password) deletes every play at once, and the
  space it used.
- Nothing is sent anywhere. Artwork is loaded by your browser from Google's image servers
  (`i.ytimg.com`, `*.googleusercontent.com`), like on YouTube Music itself.

## JSON API

Everything the page shows comes from JSON endpoints on the same port, handy for scripts and
home automation. With a password set, send the API token (`Authorization: Bearer …`) or Basic
auth. POSTs must be JSON (`Content-Type: application/json`, at most 256 KB); those marked
*action* also need the password to be set.

| Endpoint | Returns |
| --- | --- |
| `GET /api/now` | Each Echo: current song, position, playing/paused, source, next 10 songs |
| `GET /api/history?days=7&device=…&q=…&limit=50&offset=0` | Plays, newest first (`device=browser` for the web player) |
| `GET /api/stats?days=7&device=…&tz=…` | Totals, plays per day, top songs and artists (`tz`: minutes east of UTC) |
| `GET /api/devices` | Known Echos (ID tail and name), and `browser` ("Web player") once it has played something |
| `GET /api/health` | Health summary (see [MONITORING.md](MONITORING.md)) |
| `GET /api/setup?refresh=1` | The setup checklist (cached for a minute) |
| `GET /metrics` | Prometheus metrics |
| `GET /api/player` | Echos the player can send to, and whether actions are allowed |
| `GET /api/search?q=…&kind=song\|album\|artist\|playlist` | YouTube Music search |
| `GET /api/browse/home`, `/api/browse/explore`, `/api/browse/library` | Home rows, charts and moods, your playlists |
| `GET /api/browse/mood?params=…` | Playlists of a mood or genre |
| `GET /api/browse/tracks?kind=…&id=…` | The songs of a playlist, album, artist, or a song's radio |
| `POST /api/play/echo` `{"device", "mode": "now\|next\|queue\|radio", "tracks": [...]}` | Queue songs on an Echo; `radio` replaces up next (action) |
| `POST /api/play/undo` `{"device"}` | Put back what was up next before a `radio` pick (action) |
| `POST /api/play/clear` `{"device"}` | Clear an Echo's now playing and queue (action) |
| `POST /api/play/skip` `{"device"}` | Experimental skip on an Echo (action) |
| `POST /api/play/stream-link` `{"video_id"}` | A signed link to play a song in this browser (action) |
| `POST /api/play/played` `{"track", "source"}` | Record a song played in the browser in the history (action) |
| `POST /api/test-play` `{}` | A 10-minute link to a test song, for the setup page (action) |
| `POST /api/history/clear` `{}` | Delete the history (action) |
| `POST /api/login` `{"password"}` | Sign in (sets the session cookie) |
| `POST /api/logout` `{}` | Sign this browser out |
| `POST /api/logout/all` `{}` | Sign every browser out |

Pages and files: `/` (the dashboard), `/login`, `/manifest.webmanifest`, `/sw.js`,
`/app-icon.png` (with `ECHO_TUNES_APP_ICON`) and `/static/…`.
