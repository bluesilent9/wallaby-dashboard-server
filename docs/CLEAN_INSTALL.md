# Install Wallaby Dashboard Server

Wallaby Dashboard Server runs on Ubuntu or Kubuntu 26.04 LTS. The installed application is headless. Use Wallaby Wallet Desktop to connect.

| Channel | Download | Checksums |
| --- | --- | --- |
| V1 Stable | [Stable DEB](https://github.com/bluesilent9/wallaby-dashboard-server/raw/refs/heads/Stable/dist/wallaby-dashboard-server_1.0.0-1_all.deb) | [Stable SHA256SUMS.txt](https://raw.githubusercontent.com/bluesilent9/wallaby-dashboard-server/Stable/dist/SHA256SUMS.txt) |

V1 Stable is the only published Dashboard Server build. Download the DEB and matching checksum file into the same directory, then run:

```sh
sha256sum -c SHA256SUMS.txt
sudo apt install ./wallaby-dashboard-server_1.0.0-1_all.deb
```

## Upgrade an existing installation

Back up the existing server profile before starting. Do not uninstall or purge the old package first. APT removes the old application package (`wallaby-wallet-server` or `wallaby-dashboard`) and installs `wallaby-dashboard-server`. The new unit is `wallaby-dashboard-server.service`. The application still reports **V1 Stable**; `-1` is the Debian packaging revision, not a new application build.

With the old service stopped, the installer moves the profile from its earlier location to `/var/lib/wallaby-dashboard-server` and the cache to `/var/cache/wallaby-dashboard-server`. It keeps the existing service account and leaves compatibility symlinks for old data paths, not a second installation. If conflicting directories exist, migration stops rather than merging or overwriting data. Signing-device wallet material is not touched.

After installation, check `systemctl status wallaby-dashboard-server.service` and reconnect Wallet Desktop. If migration reports a conflict, keep all data directories and the backup intact; resolve the conflict before retrying configuration.

## Connect Wallaby Wallet Desktop

Install [Wallet Desktop Development](https://github.com/bluesilent9/wallaby-wallet-desktop/tree/Development) after the Server upgrade. Build 52 displays the V1 Stable badge. Use your existing configured SSH connection. The client and node services remain on their existing loopback ports, 38951 and 56443. The mobile interface remains on loopback port 56444. The planned mobile client is a separate release.

For a source installation use `python3 launch_wallaby_wallet_server.py --no-browser`. The earlier launcher is retained for existing source-installation scripts.
