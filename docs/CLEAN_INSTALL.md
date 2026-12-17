# Install Wallaby Dashboard Server

Wallaby Dashboard Server runs on Ubuntu or Kubuntu 26.04 LTS. The installed application is headless. Use Wallaby Wallet Desktop to connect.

| Channel | Download | Checksums |
| --- | --- | --- |
| V1 Stable | [Stable DEB](https://github.com/bluesilent9/wallaby-dashboard-server/raw/refs/tags/V1/dist/wallaby-dashboard-server_1.0.0_all.deb) | [Stable SHA256SUMS.txt](https://raw.githubusercontent.com/bluesilent9/wallaby-dashboard-server/V1/dist/SHA256SUMS.txt) |

V1 Stable is the only published Dashboard Server build. Download the DEB and matching checksum file into the same directory, then run:

```sh
sha256sum -c SHA256SUMS.txt
sudo apt install ./wallaby-dashboard-server_1.0.0_all.deb
```

## Upgrade an existing installation

The package ID remains `wallaby-wallet-server`. APT upgrades that package in place and replaces the older `wallaby-dashboard` package. The service is `wallaby-wallet-server.service` and runs as the unprivileged system user of the same name. It starts after installation and on boot.

Application code lives in `/usr/lib/wallaby-wallet-server`. Family records live in `/var/lib/wallaby-wallet-server`, and runtime cache lives in `/var/cache/wallaby-wallet-server`. Removal and purge preserve family records. If both legacy and current locations hold data, the migration stops so you can choose the profile to retain. Wallet files on signing devices remain managed by those devices.

## Connect Wallaby Wallet Desktop

Install [Wallet Desktop Development](https://github.com/bluesilent9/wallaby-wallet-desktop/tree/Development) after the Server upgrade. Build 52 displays the V1 Stable badge. Use your existing configured SSH connection. The client and node services remain on their existing loopback ports, 38951 and 56443. The mobile interface remains on loopback port 56444. The planned mobile client is a separate release.

For a source installation use `python3 launch_wallaby_wallet_server.py --no-browser`. The earlier launcher is retained for existing source-installation scripts.
