# Ways to run Kindle Dash

The server is one small Python program. The Kindle must be able to reach it whenever it should update.

| Where | Good for | Cost |
| --- | --- | --- |
| [The app](#the-app) | The easy way | Free |
| [From source](#from-source) | Intel Macs, and changing the code | Free |
| [Docker](#docker) | A NAS or home server | Free |
| [Raspberry Pi or Linux](#raspberry-pi-or-linux) | Always on, stays at home | The device |
| [Tailscale](#from-anywhere-with-tailscale) | Your phone from anywhere, nothing public | Free for personal use |
| [Your own server with HTTPS](#on-the-internet-with-https) | Always on, no hardware at home | A small server and a domain |
| [A container host](#a-container-host) | Always on, less to look after | Depends on the host |

Then [connect the Kindle](#connect-the-kindle).

## The app

One file, with everything it needs inside. The computer has to stay awake for the Kindle to update.

| Computer | Download |
| --- | --- |
| Mac with Apple silicon | [KindleDash-macOS-arm64.zip](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-macOS-arm64.zip) |
| Windows 10 or 11 | [KindleDash-Windows-x64.exe](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Windows-x64.exe) |
| Linux, Intel or AMD | [KindleDash-Linux-x64.tar.gz](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Linux-x64.tar.gz) |
| Linux, 64-bit ARM such as a Raspberry Pi | [KindleDash-Linux-arm64.tar.gz](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Linux-arm64.tar.gz) |

The app is not signed by Apple or Microsoft, so the first start needs one extra step:

- **Mac:** unzip it and double-click **KindleDash**. When macOS refuses, open **System Settings > Privacy & Security**, scroll down and press **Open Anyway**.
- **Windows:** double-click it. If SmartScreen appears, press **More info**, then **Run anyway**. When the firewall asks, allow **private networks**, or the Kindle cannot connect.
- **Linux:** `tar xf KindleDash-Linux-*.tar.gz && ./KindleDash`. If text looks wrong, install fonts: `sudo apt install fonts-liberation fonts-dejavu-core fonts-noto-core`.

To check a download, compare it with `SHA256SUMS.txt` on the [release page](https://github.com/nileshkant/kindle-dash/releases/latest).

A window stays open while Kindle Dash runs. Close it to stop. The web page is at <http://localhost:8080/>.

**Start at login:** on a Mac, add it under **System Settings > General > Login Items**. On Windows, press Win+R, enter `shell:startup` and put a shortcut to it there.

**Update:** stop it and replace the file with the new one. Your settings are kept, because they live elsewhere:

| System | Settings, photos and keys |
| --- | --- |
| Mac | `~/Library/Application Support/Kindle Dash` |
| Windows | `%APPDATA%\Kindle Dash` |
| Linux | `~/.local/share/kindle-dash` |

To remove Kindle Dash, delete the app and that folder.

## From source

macOS or Linux with Python 3.10 or newer:

```bash
git clone https://github.com/nileshkant/kindle-dash.git
cd kindle-dash
./start.sh
```

Open <http://localhost:8080/>. The computer has to stay awake for the Kindle to update.

**Start at login on a Mac:** `./service.sh install`. It also keeps a plugged-in Mac from falling asleep on its own. Undo with `./service.sh uninstall`.

**Update:** `git pull`, then restart it. If the plugin changed, the Kindle's menu offers the update.

## Docker

```bash
git clone https://github.com/nileshkant/kindle-dash.git
cd kindle-dash
cp .env.example .env       # set KD_PUBLIC_URL to http://<this computer's address>:8080
docker compose up -d
```

Settings and photos live in the `data` volume. Update with `git pull && docker compose up -d --build`.

The privacy switch **Only my devices** needs to see who is connecting, which Docker hides. Set `KD_TOKEN` instead.

## Raspberry Pi or Linux

```bash
sudo apt install python3-venv git fonts-liberation fonts-dejavu-core fonts-noto-core
git clone https://github.com/nileshkant/kindle-dash.git ~/kindle-dash
cd ~/kindle-dash
mkdir -p ~/.config/systemd/user && cp deploy/kindle-dash.service ~/.config/systemd/user/
systemctl --user enable --now kindle-dash
sudo loginctl enable-linger "$USER"
```

Logs: `journalctl --user -u kindle-dash`.

## From anywhere with Tailscale

The simplest way to use the page away from home without putting anything on the internet.

1. Run Kindle Dash at home in one of the ways above (not Docker).
2. Install [Tailscale](https://tailscale.com/download) on that computer and on your phone, signed in to the same account.
3. On the computer, open **Kindle > Privacy** and turn on **Only my devices**.
4. Scan the QR code on that tab with your phone.

The Kindle itself does not need Tailscale. It connects over your Wi-Fi and gets a key of its own.

## On the internet with HTTPS

You need a server with Docker, and a domain name that points to it. Ports 80 and 443 must be open.

```bash
git clone https://github.com/nileshkant/kindle-dash.git
cd kindle-dash
cat > .env <<EOF
KD_TOKEN=$(openssl rand -hex 24)
KD_PUBLIC_URL=https://dash.example.org
KD_DOMAIN=dash.example.org
KD_BIND=127.0.0.1
EOF
docker compose --profile https up -d
cat .env                   # the token is your password
```

Open `https://dash.example.org` and sign in with the token. Without `KD_TOKEN` the server refuses requests from the internet.

Your settings, API keys and photos are then stored on that server, so use a provider you trust.

## A container host

Any service that builds a `Dockerfile` will do. It needs:

- **Storage** that survives restarts, mounted at `/data`. Without it, settings and photos are lost on every deploy.
- **One instance**, always running. The program keeps its state in memory and in `/data`.
- **Environment:** `KD_TOKEN` (make one with `openssl rand -hex 24`), and `KD_PUBLIC_URL` with the address the host gives you.
- **Port** 8080, or whatever the host sets in `PORT`. Health check: `/api/health`.
- **Request time limit** of 60 seconds or more. The Kindle keeps one request open to hear about changes at once.

## Connect the Kindle

You need a jailbroken Kindle with [KOReader](https://koreader.rocks).

**On any system:** on the web page, open the **Kindle** tab and press **Download for the Kindle**. The zip holds the plugin, the server's address (and the token, if you set one, so keep the file to yourself) and a short note that says where each part goes. A [plain copy of the plugin](https://github.com/nileshkant/kindle-dash/releases/latest/download/KindleDash-Kindle.zip) is on the release page too.

**With the source code,** plug the Kindle in over USB and run this on a Mac:

```bash
./deploy-to-kindle.sh
```

On Linux, say where the Kindle is mounted: `KINDLE_MOUNT=/media/$USER/Kindle ./deploy-to-kindle.sh`. If the server runs somewhere else, add its address, and the token if you set one:

```bash
SERVER_URL=https://dash.example.org KD_TOKEN=... ./deploy-to-kindle.sh
```

Restart KOReader and choose **Tools > Kindle Dash > Open the dashboard**. The same menu has **Computer** for the server's address and **Access token** for `KD_TOKEN`.
