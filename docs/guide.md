# Gclsync user guide

[Overview](../README.md) · [Screenshots](screenshots.md) · [Testing](testing.md)

Gclsync is a small GTK 3 cloud file companion for Debian Cinnamon. Select Google Drive, Dropbox or Nextcloud in **Settings**. It starts disconnected on every login, even if it was connected at logout. The app never mounts a cloud filesystem, changes Nemo or starts a local file server.

## Install or upgrade

Quit gsync, ClySync or Gclsync first. Close any offline files you are editing. Install the [Debian dependencies](../README.md#install) first. Run these commands in your checkout or extracted source directory as the regular desktop user.

```sh
/usr/bin/python3 -B -m gclsync_app --check
sh install.sh
~/.local/bin/gclsync
```

When upgrading from Volmar gsync 0.2.0 or ClySync 0.2.1, install Gclsync **before** uninstalling the earlier version. The installer verifies the old installation, moves settings and data from the `gsync` or `clysync` directories to `gclsync` in place, and removes the old launcher and desktop entries. This preserves offline edits, account indexes and recovered files. The installer stops before making changes if it detects both earlier installations, overlapping profiles or edits to a managed file. Keep a backup of your offline work. If you already removed the old installer and its record, Gclsync leaves that profile alone. Reopen temporary Nemo views from Gclsync after connecting.

The read-only check looks for the older Volmar rclone service, reconnect timer and existing rclone mounts. Those can run independently of Gclsync. Check for pending uploads in the older client before retiring its service or timer. Do not force an unmount or delete its cache. The installer leaves existing cloud services, bookmarks, credentials, uploads and Nemo settings alone.

The runtime uses Debian’s Python 3, PyGObject, GTK 3, GLib/GIO, XApp, requests and urllib3. Install packages through Debian if missing. The package names are `python3`, `python3-gi`, `gir1.2-gtk-3.0`, `gir1.2-xapp-1.0`, `python3-requests`, `python3-urllib3`, `nemo`, `shared-mime-info` and `desktop-file-utils`. For Google sign-in use `gnome-online-accounts` and a settings frontend such as `gnome-online-accounts-gtk`. Cinnamon's XApp Status Applet displays the panel icon. No separate cloud SDK, web engine, FUSE driver or scheduled job is required.

The installer puts the program in `~/.local/lib/volmar-gclsync`, the launcher in `~/.local/bin` and desktop entries under the user's XDG directories. It registers two link formats, a menu entry and the disconnected tray autostart entry. It will refuse to overwrite unfamiliar or locally modified files. Upgrade by rerunning the installer. To uninstall, quit and run `sh uninstall.sh`. Settings, offline files and recovered work are preserved.

## Choose a service

Use the gear in the header or **Settings** in the tray. You can connect one account at a time. Switching requires disconnecting first. Save changes and choose **Connect**. Saving settings alone never starts a connection.

- **Google Drive** uses GNOME Online Accounts. Choose between Google accounts at connection time. Keep your Google login and switch off **Files** for Google in Online Accounts if GNOME otherwise advertises a Drive device. If Drive consent is missing, refresh your Google sign-in there. Gclsync never needs the GOA Files volume.
- **Dropbox** supports browser sign-in using a public Dropbox app key. Create a scoped app in the [Dropbox App Console](https://www.dropbox.com/developers/apps), choosing Full Dropbox for the entire account or App folder for narrower access. Enable account information read access, file metadata read and write, and file content read and write. Enter the public app key in Settings. On connection, authorize in the browser and paste the returned single-use authorization code. The app uses [OAuth with PKCE](https://developers.dropbox.com/oauth-guide). There is no bundled Dropbox client registration. Alternatively leave the key blank and enter a short-lived scoped API access token in the connection prompt. Never enter an app secret or account password.
- **Nextcloud** uses the HTTPS installation URL, including any installation subdirectory, and your username. For example, enter `https://cloud.example.org/nextcloud`. At connection time use a dedicated app password from your account's security settings. Use a trusted server with a valid TLS certificate. WebDAV, OCS and stable file IDs are required. Availability of search and favourites depends on the server. Gclsync does not expose a Nextcloud delete action because server-side recovery cannot be assumed.

Settings persist the selected provider, public app key, Nextcloud URL and username, palette and light/dark selection in `$XDG_CONFIG_HOME/gclsync/settings.json` (normally `~/.config/gclsync/settings.json`). Dropbox and Nextcloud credentials last for the connection and must be supplied again after disconnecting. GOA manages the Google login. The app does not save passwords, access codes, OAuth tokens or upload URLs to its settings or activity history.

## Appearance and activity

See the [panel menu](screenshots.md#the-panel-menu) and [theme previews](screenshots.md#services-and-appearance).

Select **Gruvbox**, **Srcery** or **ChromeOS** in **Light** or **Dark**. Srcery Light is a paper-toned adaptation. Clicking a tile previews the main window, menus and tray icon. Save to keep it or Cancel to revert. A minus badge means disconnected, a tick means ready, a circular arrow indicates work, pause means waiting or disconnecting, and an exclamation indicates attention is needed.

The five panel icons use a 24-unit SVG grid with a separate layout for the status badge. Cinnamon renders the vector at the requested panel size. GTK scales the header and settings icons for the current monitor.

Left-click the tray to open Gclsync. The context menu enables or disables the service, opens Nemo and offline files, syncs, cancels, retries or quits. Closing the window keeps the tray alive. While idle, Gclsync runs no periodic remote checks, token-refresh timer or background sync loop. HTTP pools are released after each operation. File monitors exist only for offline copies while connected.

## Browse with Nemo

**Open in Nemo** presents a local, read-only page of temporary references. Double-click a folder link to request its children. A file link offers the available viewing, download and offline actions. References contain random identifiers and expire on disconnect. Copying one copies only the link. Use **Save a copy** for a standalone file.

Use **New** and the item menu to upload, create folders, rename, copy or move. For moves, select **Move to**, open the destination and choose **New → Move here**. Google supports shared drives, sharing, native editor documents, stars and trash. Other providers display only supported controls. Dropbox deletion is explicitly confirmed and is subject to Dropbox retention.

## Offline files and recovery

Choose **Available offline** to copy a file or a whole folder. While connected, edits are grouped after a 2.2-second quiet period. New ordinary files inside a pinned folder can be uploaded to its online location, including a shared folder. New files directly in the top-level offline directory are ignored. Choose **Sync now** from the tray menu to reconcile changes on the server. Reconnection also checks changes made while disconnected. A normal online listing fetches metadata only.

Local deletions never automatically trash online items. Make moves or renames through the app. Local safe names may survive a cloud rename. Folder shortcuts are skipped to avoid silently fetching unrelated trees. Pin the target explicitly. Google editor files use read-only exports. Hidden and temporary files are excluded from new uploads.

**Make online only** checks the remote version, local file and directory identity before removing a clean copy. Unpin a folder at its root. **Recover versions** moves local work to **Recovered files** before fetching the remote version if accessible. Conflicts and unexpected directory replacements require review. A binary replacement needs a safe provider version. Never rely on a client check alone to serialize concurrent writers. Keep backups of important files.

## Failed and interrupted transfers

A missing progress update for about 12 seconds changes the badge and status to waiting. An active transfer can be cancelled from the tray or window. Network reads and sends run outside GTK, use finite timeouts and can be interrupted while the server is unresponsive. The failure banner and **Activity** give the reason. Choose **Retry** for the last transfer or select a pending operation. Up to eight retry entries are held per connection. Multi-file retries skip completed uploads. If an acknowledgement was lost, check the destination before retrying.

| Operation | Retry behaviour |
|---|---|
| Binary downloads | A matching file identity and server version allow an exact byte-range retry. Partial content is held in up to four open, unlinked local files per connection. |
| Google Drive uploads | Query the existing resumable session for its accepted offset and verify the source before continuing. |
| Dropbox uploads | Resume an uncommitted chunked upload of the same unchanged source. Verify offsets and the Dropbox content hash. |
| Nextcloud uploads | New files over 8 MiB use [WebDAV chunking v2](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/chunking.html) where available. Validate the staged prefix and finish with a no-overwrite move. Replacements use conditional PUT to protect the existing revision. |
| Unsupported transfers | Small single-request uploads and Google editor exports restart from the beginning. A changed source, unexpected version or unsafe range can require a fresh operation. |

Retry information is scoped to the live connection. Disconnect and quit release checkpoints. The server can retain incomplete upload sessions until they expire. Gclsync does not contact it during disconnect to remove them. A cancellation cannot undo data already committed on the server.

## Local storage and privacy

User files and the offline index are under `$XDG_DATA_HOME/gclsync`, normally `~/.local/share/gclsync`. Separate account directories contain **Files**, **Recovered** and transfer workspaces. The account index contains account identifiers, labels and email addresses. User permissions and any device encryption protect these local files. Nemo pages live under `$XDG_RUNTIME_DIR`. If Gclsync warns of unexpected files there, copy them to a permanent folder before logout. The activity list is held in memory.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No tray icon | Enable Cinnamon’s XApp Status Applet, then launch `~/.local/bin/gclsync`. |
| Drive appears as a removable device | Run `~/.local/bin/gclsync --check`. Check the Google **Files** switch in Online Accounts and look for older mount services. Protect pending work before changing them. |
| A Nemo link expired | Reconnect, return to the folder in Gclsync and choose **Open in Nemo** again. |
| An edit exists on both sides | Save separate copies before choosing **Recover versions**. Check **Recovered files** in the account menu. |
| The installer found a modified file | Preserve the reported file and review the changes. Use the original XDG directories for updates. |
