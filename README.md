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

*Gclsync 0.3.2 in ChromeOS Dark with a simulated Drive account.*

## How it works

- **Connect manually.** Right-click the panel icon to enable or disable a service. Google Drive uses your existing GNOME Online Accounts login.
- **[Drag files both ways](docs/guide.md#drag-and-drop).** Drop local files into the cloud list or onto a folder. Drag a cloud file out to Nemo or the Cinnamon desktop on X11. Both actions preserve the original.
- **Browse in Nemo.** Open a temporary local folder of links. Double-click a folder to load its contents. Gclsync installs no Nemo extension and creates no cloud mount.
- **Choose offline copies.** Use **Available offline** on a file or folder. While connected, Gclsync watches the chosen copies for edits. Use **Sync now** or reconnect to check for remote changes.
- **Control transfers.** See progress, cancel a stalled task, review failures in **Activity** and retry. Resume support depends on the provider and transfer type.
- **Match the panel.** Choose ChromeOS, Gruvbox or Srcery. [Srcery Light](docs/guide.md#appearance-and-activity) is a Gclsync adaptation. Each panel icon shows the current connection or transfer state.

[View the tray menu, all six themes and the transfer controls](docs/screenshots.md)

## Install

**[Download the latest Debian package](https://github.com/kingbonj/gclsync/releases/latest)** · [Installation and upgrades](docs/guide.md#install-or-upgrade)

Gclsync targets Debian Cinnamon on Volmar. Enable Cinnamon’s **XApp Status Applet** for the panel icon. If you previously installed Gclsync with `sh install.sh`, [remove the per-user launcher first](docs/guide.md#install-or-upgrade) to avoid shadowing the package. Settings and offline files stay in place.

For version 0.3.2, open the downloaded package with your package manager or run this in the download directory.

```sh
sudo apt install ./gclsync_0.3.2_all.deb
```

Start **Gclsync** from the applications menu as your regular desktop user. Open **Settings**, select a service and choose **Connect** when ready. For Google Drive, add your Google login in **Online Accounts**. See [service setup](docs/guide.md#choose-a-service) for details.

Right-click the panel icon and select **Check for updates…** to look for newer stable builds. Choose where to save the `.deb`. Gclsync checks its size and SHA-256 digest against GitHub’s metadata. You control installation. [How updates work](docs/guide.md#check-for-updates)

### Install from source instead

Use the following commands for a per-user installation. The read-only check looks for an older Drive service or mount.

```sh
sudo apt install git python3 python3-gi python3-requests python3-urllib3 python3-xlib \
  gir1.2-gtk-3.0 gir1.2-xapp-1.0 librsvg2-common nemo ca-certificates \
  shared-mime-info desktop-file-utils libglib2.0-bin
git clone https://github.com/kingbonj/gclsync.git
cd gclsync
/usr/bin/python3 -B -m gclsync_app --check
sh install.sh
~/.local/bin/gclsync
```

For Google Drive, also install `gnome-online-accounts` and an Online Accounts settings app. Quit the per-user installation and run `sh uninstall.sh` from the checkout to remove it.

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
