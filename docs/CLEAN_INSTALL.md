# Install Wallaby Dashboard Server

Wallaby Dashboard Server runs on Ubuntu or Kubuntu 26.04 LTS. The installed application is headless. Use Wallaby Wallet Desktop to connect.

| Channel | Download | Checksums |
| --- | --- | --- |
| V2 Build 1 (Development) | [Development DEB](https://raw.githubusercontent.com/bluesilent9/wallaby-dashboard-server/dbf03ab1527fed9e1a7599cdd82ab385e6a04e3f/dist/wallaby-dashboard-server_2.0.0~dev1-1_all.deb) | [Development SHA256SUMS.txt](https://raw.githubusercontent.com/bluesilent9/wallaby-dashboard-server/dbf03ab1527fed9e1a7599cdd82ab385e6a04e3f/dist/SHA256SUMS.txt) |
| V1 Stable | [Stable DEB](https://github.com/bluesilent9/wallaby-dashboard-server/raw/refs/heads/Stable/dist/wallaby-dashboard-server_1.0.0-1_all.deb) | [Stable SHA256SUMS.txt](https://raw.githubusercontent.com/bluesilent9/wallaby-dashboard-server/Stable/dist/SHA256SUMS.txt) |

V2 Build 1 is the current Development build. V1 is the latest Stable release. For Development, download the Development DEB and its checksum file into the same directory, then run:

```sh
sha256sum -c SHA256SUMS.txt
sudo apt install ./wallaby-dashboard-server_2.0.0~dev1-1_all.deb
```

For V1 Stable, follow the [Stable installation guide](https://github.com/bluesilent9/wallaby-dashboard-server/blob/Stable/docs/CLEAN_INSTALL.md).

## Upgrade an existing installation

Back up the existing server profile before starting. Do not uninstall or purge the old package first. APT removes the old application package (`wallaby-wallet-server` or `wallaby-dashboard`) and installs `wallaby-dashboard-server`. The new unit is `wallaby-dashboard-server.service`. The Development package reports **V2 Build 1**. The trailing `-1` is the Debian packaging revision.

With the old service stopped, the installer moves the profile from its earlier location to `/var/lib/wallaby-dashboard-server` and the cache to `/var/cache/wallaby-dashboard-server`. It keeps the existing service account and leaves compatibility symlinks for old data paths, not a second installation. If conflicting directories exist, migration stops rather than merging or overwriting data. Signing-device wallet material is not touched.

After installation, check `systemctl status wallaby-dashboard-server.service` and reconnect Wallet Desktop. If migration reports a conflict, keep all data directories and the backup intact; resolve the conflict before retrying configuration.

## Connect Wallaby Wallet Desktop

Install [Wallet Desktop Development](https://github.com/bluesilent9/wallaby-wallet-desktop/tree/Development) after the Server upgrade. Use Build 53 for the updated profile screen and passwordless save. New backups containing Bitaroo keys need V2 Build 1 or later to restore. Use your existing configured SSH connection. The client and node services remain on their existing loopback ports, 38951 and 56443. The mobile interface remains on loopback port 56444. The planned mobile client is a separate release.

For a source installation use `python3 launch_wallaby_wallet_server.py --no-browser`. The earlier launcher is retained for existing source-installation scripts.
