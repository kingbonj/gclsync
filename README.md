<p align="center">
  <img src="gclsync_app/icons/gclsync.svg" width="88" height="88" alt="">
</p>

<h1 align="center">Gclsync</h1>

<p align="center">On-demand access to Google Drive, OneDrive, Dropbox and Nextcloud for Linux desktops.</p>

<p align="center">
  <a href="https://github.com/kingbonj/gclsync/releases/download/v0.5.2/gclsync_0.5.2_all.deb"><strong>Stable 0.5.2 (.deb)</strong></a> ·
  <a href="#install">Install</a> ·
  <a href="docs/guide.md">User guide</a> ·
  <a href="docs/screenshots.md">Screenshots</a> ·
  <a href="docs/testing.md">Testing</a>
</p>

**0.7.2 source preview.** [Review matching names](docs/guide.md#when-names-match) before replacing an online file. Downloads now keep both copies automatically. [Upload whole folders or add another drop to the queue](docs/guide.md#drag-and-drop) while a transfer runs. [Select files and folders together](docs/guide.md#select-multiple-files-and-folders) to download, move or remove them. This checkout also adds OneDrive, detachable tabs, grid view and resizable columns. It improves Google token renewal after sleep and preserves upload progress if renewal fails. The 0.5.2 release linked above predates those features. [Build the new package](docs/guide.md#debian-package) to try them.

Gclsync starts disconnected. Connect when you need a file, browse in Gclsync or your file manager, and choose which files to keep offline. Your desktop can start without waiting for a cloud mount.

![OneDrive, Google Drive, Dropbox and Nextcloud in four tabs](docs/screenshots/four-tabs.png)

*Gclsync 0.6.1 in Gruvbox Dark with four simulated accounts on Cinnamon.*

**[Set up Google Drive on Linux](GOOGLE-SETUP.md)**

- **Desktop sync** needs a GNOME Online Accounts login with Drive permission. Some builds omit Drive. On Cinnamon, KDE Plasma and Xfce you can use the standalone `gnome-online-accounts-gtk` app. With Drive permission, [access renews on demand](GOOGLE-SETUP.md#when-access-tokens-expire) without a personal Google Cloud project.
- **Browser sync** requires a Google Desktop app OAuth client supplied by you or your administrator. Gclsync ships no Google credentials and provides no hosted login service.
- **Website only** opens Google Drive with your usual browser login. Gclsync stays disconnected.

**[Set up OneDrive on Linux](ONEDRIVE-SETUP.md)**

Use your own or your administrator’s Microsoft desktop application ID. Choose OneDrive in **Settings** to use it alone. To keep Google Drive connected too, select **+ → OneDrive** and connect in the new tab. One tray icon shows both services. Each service keeps its own account, offline files and transfer controls.

## Tabs and windows

Drag a service tab to reorder it, drop it on the desktop to give it a window of its own, or drop it onto another Gclsync window’s tab strip to bring it back. Transfers keep running as you move the tab. You can also choose **Services → Open in new window** or **Move tab to new window**.

![OneDrive and Google Drive in one Gclsync window](docs/screenshots/tabs.png)

*Simulated accounts on Cinnamon. [See both layouts](docs/screenshots.md#tabs-and-windows) · [Keyboard shortcuts and tab controls](docs/guide.md#tabs-and-windows)*

## List and grid views

Switch views beside Refresh or drag a column divider to resize it. Each service remembers its own layout. Grid view uses local icons, so browsing never downloads previews. On Cinnamon, left-click the cloud in the tray to minimise all Gclsync windows and click again to maximise them.

Drag a selection box or tick checkboxes in either view. Ctrl+click adds individual items and Shift+click selects a range. The toolbar shows how many items you selected and which actions are available. [See the steps and provider limits](docs/guide.md#select-multiple-files-and-folders).

[![Four selected files and folders in Grid view with Download, Move and Trash actions](docs/screenshots/selection-grid.png)](docs/screenshots.md#list-and-grid)

## When names match

Choose **Replace**, **Keep both**, **Skip** or **Cancel upload** when a manual upload matches an online file. Gclsync checks queued uploads as they start. A duplicate download automatically becomes `Report (1).pdf`, then `Report (2).pdf`. [See when replacement is available](docs/guide.md#when-names-match).

[![Gclsync showing the existing online file, local size and proposed numbered copy](docs/screenshots/upload-conflict.png)](docs/screenshots.md#upload-conflicts)

## Folder uploads and queue

Drag another selection in while an upload is running. Confirm its destination and choose **Add to queue**. The current upload continues. Click the queued count to remove a waiting job. [Read about cancellations, retries and skipped entries](docs/guide.md#drag-and-drop).

[![An upload in progress on Cinnamon with a separate folder and file ready to join the queue](docs/screenshots/upload-queue.png)](docs/screenshots.md#drag-and-drop)

## How it works

- **Connect manually.** Use the window or panel menu to enable or disable a service. Google Drive supports [browser sign-in](docs/guide.md#google-sign-in-without-gnome) or an existing GNOME Online Accounts login.
- **[Drag files both ways](docs/guide.md#drag-and-drop).** Drop files and folders into either view or onto a folder. Review the destination and choose **Upload** or **Add to queue**. Drag out to compatible X11 destinations or choose **Save a copy** on Wayland. Both actions preserve the original.
- **Browse in your file manager.** Use Dolphin, GNOME Files, Nemo, Thunar or another default directory handler. Double-click a folder to load its contents. Gclsync installs no file manager extension and creates no cloud mount.
- **[Choose offline copies](docs/guide.md#offline-files-and-recovery).** Browse listings without downloading files. Choose **Save a copy** for a one-time download or **Available offline** to keep a file in sync. Confirming an entire folder includes subfolders and future additions.
- **[Edit offline](docs/guide.md#editing-offline-files).** Save changes locally and reconnect to sync them. If both copies changed, review the conflict and recover your edits separately.
- **Control transfers.** See progress, cancel a stalled task, review failures in **Activity** and retry. Resume support depends on the provider and transfer type.
- **Match the panel.** Choose ChromeOS, Gruvbox or Srcery. [Srcery Light](docs/guide.md#appearance-and-activity) is a Gclsync adaptation. The arrow turns anticlockwise during transfers, sync and file operations.

[View the tray menu, all six themes and the transfer controls](docs/screenshots.md)

## Install

**[Download stable Gclsync 0.5.2 for Debian](https://github.com/kingbonj/gclsync/releases/download/v0.5.2/gclsync_0.5.2_all.deb)** · [SHA-256](https://github.com/kingbonj/gclsync/releases/download/v0.5.2/gclsync_0.5.2_all.deb.sha256) · [Release notes](https://github.com/kingbonj/gclsync/releases/tag/v0.5.2) · [Upgrade instructions](docs/guide.md#install-or-upgrade)

Gclsync uses Cinnamon’s XApp on X11 or an AppIndicator on compatible panels, including KDE Plasma and Xfce. GNOME users can open the app directly or enable a tray extension. See [Linux desktop requirements](docs/guide.md#linux-desktops). If you previously installed Gclsync with `sh install.sh`, [remove the per-user launcher first](docs/guide.md#install-or-upgrade) to avoid shadowing the package. Settings and offline files stay in place.

Quit Gclsync before upgrading. Open the downloaded package with your package manager or run this command in the download directory.

```sh
sudo apt install ./gclsync_0.5.2_all.deb
```

Start **Gclsync** from the applications menu as your regular desktop user. Open **Settings**, select a service and choose **Connect** when ready. For Google, **Setup help** explains each sign-in option. See [service setup](docs/guide.md#choose-a-service) for details.

Open the account menu or panel menu and select **Check for updates…** to look for newer stable builds. Choose where to save the `.deb`. Gclsync checks its size and SHA-256 digest against GitHub’s metadata. You control installation. [How updates work](docs/guide.md#check-for-updates)

### Install from source instead

Use the following commands on Debian for a per-user installation. On other distributions install [the equivalent dependencies](docs/guide.md#linux-desktops), then run `sh install.sh` from the extracted source folder. The read-only check looks for an older Drive service or mount.

```sh
sudo apt install git python3 python3-gi python3-requests python3-urllib3 python3-xlib \
  gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 librsvg2-common hicolor-icon-theme ca-certificates \
  shared-mime-info desktop-file-utils libglib2.0-bin
git clone https://github.com/kingbonj/gclsync.git
cd gclsync
/usr/bin/python3 -B -m gclsync_app --check
sh install.sh
~/.local/bin/gclsync
```

Install `gnome-online-accounts` and a settings frontend only if you want to use a GNOME login. Quit the per-user installation and run `sh uninstall.sh` from the checkout to remove it.

## Troubleshooting

Open **Account → Error log…** for local diagnostics. If the app cannot start, check `~/.local/state/gclsync/errors.log` or [your XDG state directory](docs/guide.md#error-log). No logs are sent automatically.

## Before using important files

**Start with a disposable test folder.** New files inside a folder marked for offline use can upload automatically, including in shared folders. Deleting a local file does not automatically delete the cloud copy. A temporary file link expires on disconnect. To keep an independent file, choose **Save a copy** and save it outside synced folders.

The automated tests use simulated services. Isolated Linux sessions exercised Cinnamon, GNOME Shell, Xfce, KDE Plasma and four file managers. Live provider sign-in, remote writes and battery use on Volmar still need verification. See [test coverage and limitations](docs/testing.md).

## Documentation

| Guide | What it covers |
| --- | --- |
| [Google Drive setup](GOOGLE-SETUP.md) | Desktop accounts, browser authorization and website-only access |
| [User guide](docs/guide.md) | Sign-in, desktop support, offline edits, conflicts, retries and error logs |
| [Screenshot gallery](docs/screenshots.md) | The desktop app, panel menu, settings, status icons and transfers |
| [Testing and development](docs/testing.md) | Run the tests, rebuild the icons and verify changes safely |

## Licence

Gclsync is independent software released under [GPL-3.0-or-later](LICENSE). See [licensing notes](LICENSING.md) for third-party services and trademarks.
