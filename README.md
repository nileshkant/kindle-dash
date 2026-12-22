# Kindle Dash

[![Tests](https://github.com/nileshkant/kindle-dash/actions/workflows/test.yml/badge.svg)](https://github.com/nileshkant/kindle-dash/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-black)](LICENSE)

Turn an old, jailbroken Kindle into a live desk display: clock, weather, calendar, to-dos, news, markets and photos. A small server draws every screen for e-ink, a [KOReader](https://koreader.rocks) plugin shows them, and a web page controls it all.

![Three Kindles showing a photo, the dashboard and a to-do list](docs/images/hero.png)

- **Touch works.** Tick a task on the Kindle and it is ticked on your phone, and the other way round.
- **Changes appear almost at once,** and only the part of the screen that changed is redrawn.
- **Yours.** No account, no tracking, no cloud needed. You can use it without a single API key.
- **Small.** One file to download, or Python and four packages. No database.

## Quick start

You need a jailbroken Kindle with KOReader, and a computer on the same Wi-Fi.

1. **Download the app and start it.** Nothing else to install. Its web page opens by itself at <http://localhost:8080/>.

   | Computer | Download |
   | --- | --- |
   | Mac with Apple silicon | [KindleDash-macOS-arm64.zip](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-macOS-arm64.zip) |
   | Windows 10 or 11 | [KindleDash-Windows-x64.exe](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Windows-x64.exe) |
   | Linux, Intel or AMD | [KindleDash-Linux-x64.tar.gz](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Linux-x64.tar.gz) |
   | Linux, 64-bit ARM such as a Raspberry Pi | [KindleDash-Linux-arm64.tar.gz](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Linux-arm64.tar.gz) |

   Your computer will warn you, because the app is not signed by Apple or Microsoft: [how to open it](docs/DEPLOY.md#the-app).
2. **Put the plugin on the Kindle.** Download [KindleDash-Kindle.zip](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Kindle.zip), unzip it and copy the folder `kindledash.koplugin` into `koreader/plugins/` on the Kindle.
3. **Restart KOReader** and choose **Tools > Kindle Dash > Open the dashboard**. The Kindle finds the computer by itself.

After this first time, plugin updates install over Wi-Fi.

Leave the Kindle on a charger. While the dashboard is open the Kindle stays awake, except on battery power at 12% or less.

**Which Kindles?** It is made for the Paperwhite 3 (1072 × 1448). On other screen sizes the plugin scales the picture, which has not been tested on real devices.

### From source

For macOS, including Intel Macs, or Linux, with Python 3.10 or newer:

```bash
git clone https://github.com/nileshkant/kindle-dash.git
cd kindle-dash
./start.sh
```

Open <http://localhost:8080/>. Then plug the Kindle in over USB, and in a second terminal:

```bash
./deploy-to-kindle.sh
```

## Other ways to run it

| Where | Good for |
| --- | --- |
| [The app](docs/DEPLOY.md#the-app) | The easy way |
| [From source](docs/DEPLOY.md#from-source) | Intel Macs, and changing the code |
| [Docker](docs/DEPLOY.md#docker) | A NAS or home server |
| [Raspberry Pi or Linux](docs/DEPLOY.md#raspberry-pi-or-linux) | Always on, stays at home |
| [Tailscale](docs/DEPLOY.md#from-anywhere-with-tailscale) | Your phone from anywhere, nothing public |
| [Your own server with HTTPS](docs/DEPLOY.md#on-the-internet-with-https) | Always on, no hardware at home |
| [A container host](docs/DEPLOY.md#a-container-host) | Always on, less to look after |

Step by step: [docs/DEPLOY.md](docs/DEPLOY.md).

## The web page

| Today | Sources and API keys | Kindle |
| --- | --- | --- |
| ![To-dos, note and live view](docs/images/web-today.png) | ![Fields for API keys](docs/images/web-sources.png) | ![Brightness, light schedule and privacy](docs/images/web-kindle.png) |

## API keys

All optional. Add them on the web page under **Sources > API keys**.

| Key | Adds | Get one, free |
| --- | --- | --- |
| Unsplash | Photos from Unsplash topic, collection, search, profile and photo pages | [unsplash.com/oauth/applications](https://unsplash.com/oauth/applications), copy the *Access Key* |
| Pexels | Photos from a Pexels search | [pexels.com/api](https://www.pexels.com/api/) |

Keys are saved in `config.json` on the server and are never sent back to the browser. You can also set `UNSPLASH_ACCESS_KEY` and `PEXELS_API_KEY` in the environment; then nothing is written to disk.

Weather, markets, news, calendars, “On this day”, paintings and the daily photo set need no key.

## Screens

| Screen | Shows |
| --- | --- |
| Dashboard | Clock, weather, next events, to-dos, markets, headlines, habits or a note. You choose the sections |
| Clock | Bold, classic, analogue or in words |
| Weather | Now, next 12 hours, the week |
| Agenda | Any calendar with an iCal address: Google, Apple, Outlook |
| To-do, Habits | Tick them on the Kindle or the web page |
| Focus timer | Work and break rounds, with controls on the Kindle |
| Markets | Prices and five-day trend from Yahoo Finance |
| News | A front page with pictures, made from RSS or Atom feeds, or one big story at a time to read from across the room |
| Quote of the day | With “On this day” from Wikipedia |
| Note | A message for whoever walks past |
| World & countdowns | Other cities, and days until something |
| Photo | Your uploads, paintings from The Met, a daily photo set, Google Photos, Pexels, image links, or Unsplash topic, collection, search, profile and photo pages (with a free Unsplash access key) |

| | | | |
| --- | --- | --- | --- |
| ![Weather](docs/images/weather.png) | ![Agenda](docs/images/agenda.png) | ![Markets](docs/images/stocks.png) | ![News](docs/images/news.png) |
| ![Habits](docs/images/habits.png) | ![Focus timer](docs/images/focus.png) | ![Quote of the day](docs/images/daily.png) | ![World clock and countdowns](docs/images/world.png) |
| ![Bold clock](docs/images/clock-bold.png) | ![Analogue clock](docs/images/clock-minimal.png) | ![Clock in words](docs/images/clock-words.png) | ![Dark dashboard](docs/images/dashboard-dark.png) |

Every screen also works sideways:

<img src="docs/images/dashboard-landscape.png" alt="Dashboard in landscape" width="560">

News can show one story at a time, in letters you can read from across the room:

<img src="docs/images/news-big.png" alt="One news story filling the screen" width="300">

They can rotate, change by time of day, or stay on one. The page also has dark mode (always, after sunset or at set times), quiet hours and a time per screen.

## Light

The **Kindle** tab has a brightness slider and a light schedule, such as 52% from 18:00 until 23:00. When a scheduled time ends, the light goes back to what it was before. The latest change wins, whether it came from the slider, the schedule or the Kindle itself (menu, **Brightness**). The dashboard has to be open on the Kindle.

## Touch

| Touch | Does |
| --- | --- |
| Left or right edge, or swipe sideways | Previous or next screen |
| Swipe up or down | Next page or photo |
| A task, habit or button | Ticks or presses it |
| A dashboard section | Opens it full screen |
| Top or middle, or hold | Menu |

A screen reached by swiping stays for two minutes. One picked from the menu stays until you choose Auto-rotate there, or change what the Kindle shows on the web page. **Screens** on the web page has a setting for who wins: the latest choice, the web page or the Kindle. A screen with nothing on it never stays.

## If something is wrong

- **A black dot in the top right corner:** the Kindle cannot reach the server. It keeps the last picture and keeps trying. If the router gave the computer a new address, the Kindle searches the Wi-Fi network for it.
- **The Kindle does not react to touch:** press its power button once. If that does nothing, hold the button for about 40 seconds until it restarts, then open the dashboard again. Plugins older than 2.4.1 could cause this on battery power: choose **Update this plugin** in the Kindle's menu.
- **It stops at night:** the computer probably went to sleep. The server only answers while it is awake.
- **A source shows nothing:** the **Sources** tab says what went wrong for each one.
- **The web page says it needs a token, or is private:** see [Privacy](#privacy).

## Privacy

Settings, photos and calendar addresses stay on the computer that runs the server. The server contacts only the sources you use. For news pictures that includes the web pages of the stories shown.

**Only my devices** (Kindle tab, Privacy) refuses everyone except this computer, devices signed in to your own [Tailscale](https://tailscale.com) account, and Kindles that hold a key. A Kindle already in use collects its key by itself; press **Add a Kindle** for another one. **Forget** takes a Kindle's key away. With this on, open the page from your phone through its Tailscale address, at home or away. Traffic between the Kindle and the computer is protected only by your Wi-Fi password. Do not share the port with `tailscale funnel` or a router port forward.

With it off, anyone on your network can open the web page. To require a token instead, start with `KD_TOKEN=something ./start.sh`, sign in on the web page with it, and run the deploy script with the same `KD_TOKEN`.

Requests from the internet are refused unless `KD_TOKEN` is set. Traffic is not encrypted by the server itself, so put HTTPS in front of it there: [how](docs/DEPLOY.md#on-the-internet-with-https).

| Variable | Meaning |
| --- | --- |
| `PORT`, `HOST` | Where to listen. Default 8080 on all interfaces |
| `KD_TOKEN` | Require this token |
| `KD_PUBLIC_URL` | Address to put in QR codes, for Docker or a proxy |
| `KD_ALLOWED_HOSTS` | Extra host names to accept, separated by commas |
| `KD_CONFIG_PATH`, `KD_PHOTOS_DIR`, `KD_CACHE_DIR` | Where data lives |
| `PEXELS_API_KEY`, `UNSPLASH_ACCESS_KEY`, `GPHOTOS_ALBUM_URL` | Used when the setting is empty. Never written to disk |
| `KD_DEBUG=1` | Log every request |

## For developers

Issues and pull requests are welcome. `./run-tests.sh` runs everything against throwaway data, so your own settings are safe. `tools/screenshots.py` redraws the pictures above from made-up data. Please never put your `config.json` in an issue: it holds your keys.

| File | Job |
| --- | --- |
| `server.py` | HTTP, API, uploads |
| `director.py` | What each Kindle shows and when: rotation, holds, quiet hours, focus timer, changed areas |
| `renderer.py`, `eink.py`, `photo.py`, `qr.py` | Drawing |
| `fetchers.py`, `feeds.py` | Sources, caching, parsing |
| `access.py` | Who may connect: Tailscale devices, Kindle keys |
| `storage.py` | Validated settings with a backup |
| `kindle-client/kindledash.koplugin` | The plugin. Raise `VERSION` to offer an update |

To make a release, raise `VERSION` in `server.py`, write `docs/releases/v<version>.md` and push the tag `v<version>`. GitHub builds each app, starts it, checks it and publishes the files.

The plugin asks `GET /frame.png?dev=<id>&nav=<tick|next|prev|up|down|goto:X|pin:X|auto>&have=<etag>` and gets a PNG, or 204 if nothing changed. Headers carry the touch zones, the changed areas and when to ask again. `GET /api/poll?since=<version>` answers as soon as anything changes.

## Credits and licence

[MIT](LICENSE). Weather by [Open-Meteo](https://open-meteo.com), “On this day” from [Wikipedia](https://www.wikipedia.org), paintings from [The Met's Open Access collection](https://www.metmuseum.org/about-the-met/policies-and-documents/open-access). The painting in the pictures is *Gamecocks* by Katsushika Hokusai, public domain. Fonts come from your system and are not included.

Not affiliated with Amazon or KOReader. Kindle is a trademark of Amazon.
