<p align="center">
  <img src="gclsync_app/icons/gclsync.svg" width="88" height="88" alt="">
</p>

<h1 align="center">Gclsync</h1>

<p align="center">On-demand access to Google Drive, Dropbox and Nextcloud for Debian Cinnamon.</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="docs/guide.md">User guide</a> ·
  <a href="docs/screenshots.md">Screenshots</a> ·
  <a href="docs/testing.md">Testing</a>
</p>

Gclsync starts disconnected in the Cinnamon panel. Connect when you need a file, browse in Gclsync or Nemo, and choose which files to keep offline. Your desktop can start without waiting for a cloud mount.

![Gclsync showing My Drive, seven online-only items and an offline copy of Release notes](docs/screenshots/drive.png)

*Gclsync 0.2.2 in ChromeOS Dark with a simulated Drive account.*

## How it works

- **Connect manually.** Right-click the panel icon to enable or disable a service. Google Drive uses your existing GNOME Online Accounts login.
- **Browse in Nemo.** Open a temporary local folder of links. Double-click a folder to load its contents. Gclsync installs no Nemo extension and creates no cloud mount.
- **Choose offline copies.** Use **Available offline** on a file or folder. While connected, Gclsync watches the chosen copies for edits. Use **Sync now** or reconnect to check for remote changes.
- **Control transfers.** See progress, cancel a stalled task, review failures in **Activity** and retry. Resume support depends on the provider and transfer type.
- **Match the panel.** Choose ChromeOS, Gruvbox or Srcery in light or dark. Each panel icon shows the current connection or transfer state.

[View the tray menu, all six themes and the transfer controls](docs/screenshots.md)

## Install

Gclsync was developed for Debian Cinnamon on Volmar. It uses GTK 3, XApp and the system Python. Enable Cinnamon’s **XApp Status Applet** to see the panel icon.

Install the desktop dependencies on Debian with an administrator account.

```sh
sudo apt install git python3 python3-gi python3-requests python3-urllib3 \
  gir1.2-gtk-3.0 gir1.2-xapp-1.0 librsvg2-common nemo \
  shared-mime-info desktop-file-utils libglib2.0-bin
```

For Google Drive, also install `gnome-online-accounts` and add your Google account in **Online Accounts**. See [service setup](docs/guide.md#choose-a-service) for sign-in options.

Run the following as your regular desktop user. The check looks for an older Volmar Drive service or mount. It makes no changes.

```sh
git clone https://github.com/kingbonj/gclsync.git
cd gclsync
/usr/bin/python3 -B -m gclsync_app --check
sh install.sh
~/.local/bin/gclsync
```

Open **Settings**, select one provider and save. Choose **Connect** when you are ready. Closing the window leaves the panel icon running. Choose **Quit Gclsync** to exit.

Already using gsync or ClySync? [Read the upgrade instructions](docs/guide.md#install-or-upgrade) before removing the old version. To uninstall Gclsync, quit it and run `sh uninstall.sh` from this checkout. Offline files and settings remain on disk.

## Before using important files

**Start with a disposable test folder.** New files inside a folder marked for offline use can upload automatically, including in shared folders. Deleting a local file does not automatically delete the cloud copy. A Nemo link expires on disconnect. Choose **Save a copy** for a standalone file.

The automated tests use simulated services. An isolated Debian Cinnamon session also exercised the tray, Nemo, transfer controls and offline edits. Live provider sign-in, remote writes and battery use on Volmar still need verification. See [test coverage and limitations](docs/testing.md).

## Documentation

| Guide | What it covers |
| --- | --- |
| [User guide](docs/guide.md) | Sign-in, installation, upgrades, Nemo, offline edits, conflicts and retries |
| [Screenshot gallery](docs/screenshots.md) | The desktop app, panel menu, settings, status icons and transfers |
| [Testing and development](docs/testing.md) | Run the tests, rebuild the icons and verify changes safely |

## Licence

Gclsync is independent software released under [GPL-3.0-or-later](LICENSE). See [licensing notes](LICENSING.md) for third-party services and trademarks.
