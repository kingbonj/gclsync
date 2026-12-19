# Gclsync 0.7.2 user guide

[Overview](../README.md) · [Screenshots](screenshots.md) · [Testing](testing.md)

Gclsync is a small GTK 3 cloud file companion for Linux desktops. Use Google Drive, OneDrive, Dropbox or Nextcloud on its own, group services in tabs or split them across windows. It starts disconnected on every login, even if it was connected at logout. The app never mounts a cloud filesystem, modifies your file manager or starts a local file server.

**Google Drive requires your own setup.** Use a GNOME Online Accounts login with Drive permission, or supply a Google Desktop app OAuth client for browser sync. **Open Drive website (no sync)** works with an ordinary Google login. See [Google setup on Linux](../GOOGLE-SETUP.md).

**OneDrive requires a Microsoft desktop application ID.** You or your administrator supplies the ID. [Set up OneDrive](../ONEDRIVE-SETUP.md) for a personal or work or school account.

## Install or upgrade

For other distributions, follow [the per-user source instructions](#per-user-installation-from-source). The package downloader currently offers Debian packages only.

### Debian package

Download the [0.7.2 Debian package](https://github.com/kingbonj/gclsync/releases/download/v0.7.2/gclsync_0.7.2_all.deb) and [SHA-256 file](https://github.com/kingbonj/gclsync/releases/download/v0.7.2/gclsync_0.7.2_all.deb.sha256) to the same folder. You can also [build both from source](testing.md#build-the-debian-package).

Before upgrading, finish any pending uploads and retries. Choose **Quit Gclsync** from the panel menu. Closing a window can leave the tray running. In the folder containing both downloads, verify the checksum and install the package.

```sh
sha256sum -c gclsync_0.7.2_all.deb.sha256 && sudo apt install ./gclsync_0.7.2_all.deb
```

Launch **Gclsync** from the applications menu or run `/usr/bin/gclsync` as your regular user. To remove the system package, quit the tray and run `sudo apt remove gclsync`. Your profile stays in your home directory.

**Moving from a per-user installation?** Quit the tray and run `sh uninstall.sh` in the source checkout as your normal user before installing the Debian package. This removes the old launcher and desktop entries while keeping your files, preferences and account index. Otherwise the per-user entries can hide a system update. If you still have gsync or ClySync, use the per-user migration below first, then uninstall that per-user copy.

### Per-user installation from source

Quit gsync, ClySync or Gclsync first. Close any offline files you are editing. Install the dependencies listed below for your distribution. Run these commands in your checkout or extracted source directory as the regular desktop user.

```sh
/usr/bin/python3 -B -m gclsync_app --check
sh install.sh
~/.local/bin/gclsync
```

When upgrading from Volmar gsync 0.2.0 or ClySync 0.2.1, install Gclsync **before** uninstalling the earlier version. The installer verifies the old installation, moves settings and data from the `gsync` or `clysync` directories to `gclsync` in place, and removes the old launcher and desktop entries. This preserves offline edits, account indexes and recovered files. The installer stops before making changes if it detects both earlier installations, overlapping profiles or edits to a managed file. Keep a backup of your offline work. If you already removed the old installer and its record, Gclsync leaves that profile alone. Reopen temporary file manager views from Gclsync after connecting.

The read-only check looks for the older Volmar rclone service, reconnect timer and existing rclone mounts. Those can run independently of Gclsync. Check for pending uploads in the older client before retiring its service or timer. Do not force an unmount or delete its cache. The installer leaves existing cloud services, bookmarks, credentials, uploads and file manager settings alone.

Use your distribution’s system Python 3.10 or newer with PyGObject, GTK 3, GLib/GIO, Requests, urllib3, CA certificates and SVG support. The installer also needs the shared MIME database and desktop-file-utils. On Debian, install `python3`, `python3-gi`, `gir1.2-gtk-3.0`, `python3-requests`, `python3-urllib3`, `ca-certificates`, `librsvg2-common`, `hicolor-icon-theme`, `shared-mime-info` and `desktop-file-utils`. Other distributions use different package names. The installer expects `/usr/bin/python3` and standard XDG desktop utilities.

## Linux desktops

| Desktop | How to open Gclsync |
| --- | --- |
| Cinnamon X11 | Keep the XApp Status Applet and XApp bindings enabled. The Debian bindings are `gir1.2-xapp-1.0`. |
| KDE Plasma, Xfce and other StatusNotifierItem panels | Use the tray menu with the Ayatana AppIndicator 3 or compatible AppIndicator 3 bindings. On Debian, install `gir1.2-ayatanaappindicator3-0.1`. |
| GNOME Shell | Launch Gclsync from Applications. For a panel icon, also enable a compatible [AppIndicator extension](https://extensions.gnome.org/extension/615/appindicator-support/) and install the indicator bindings. |
| Other desktops | The window works without a panel. A compatible legacy X11 tray can display a GTK status icon. |

The login entry starts disconnected. It allows about eight seconds for the panel to register. With no host and no work, the hidden instance exits. You can open Gclsync at any time from Applications. Closing the window hides it when a tray is available. With no panel, closing the last visible window quits the app and asks first if any service is connected or working. If a panel goes away during a job, Gclsync waits briefly for it to restart, then brings the window back so you can monitor the transfer.

GNOME Online Accounts is optional. Google Drive can use [browser sign-in](#google-sign-in-without-gnome) on any supported desktop. To reuse an existing GNOME login, install `gnome-online-accounts` and a frontend such as `gnome-online-accounts-gtk`. Gclsync cannot read KDE’s native Online Accounts store. OneDrive, Dropbox and Nextcloud work independently of GNOME Online Accounts. No separate cloud SDK, web engine, FUSE driver or scheduled job is required.

## Installation paths and removal

**Debian package.** The launcher is `/usr/bin/gclsync`. The application lives under `/usr/share/gclsync`, and both setup guides are in `/usr/share/doc/gclsync`. Use `sudo apt remove gclsync` to remove the package.

**Per-user installation.** The installer puts the program in `~/.local/lib/volmar-gclsync`, the launcher in `~/.local/bin` and desktop entries under the user's XDG directories. It registers two link formats, a menu entry and the disconnected tray autostart entry. It will refuse to overwrite unfamiliar or locally modified files. Upgrade by rerunning the installer. To uninstall, quit and run `sh uninstall.sh`. Settings, offline files and recovered work are preserved.

## Check for updates

Open the panel or account menu and choose **Check for updates…**. Gclsync contacts the public [kingbonj/gclsync releases page](https://github.com/kingbonj/gclsync/releases) through the GitHub API. This works while disconnected from cloud storage. There is no scheduled check or startup request.

If a newer stable version is available, review the version, filename and size. Select **Download .deb**, then choose a local folder. The footer shows progress and lets you cancel. Gclsync checks the size, SHA-256 digest supplied by GitHub and Debian package header before saving the file. An existing package is kept and the new download gets a numbered name. A failed or cancelled download can be retried from the beginning.

After verification, choose **Open folder** to find the package. Quit Gclsync before installing it. The app never runs the package or asks for an administrator password. The digest verifies consistency with GitHub’s release metadata. It is not an independent signature from the maintainer.

## Choose a service

**One service.** Open **Settings**, select the service, save its sign-in details and choose **Connect**. On the next launch only that service appears, disconnected. You can use OneDrive without a Google account.

**Several services.** With Google Drive open, select **+ → OneDrive** in the tab strip and choose **Connect** on the OneDrive tab. Google Drive stays connected. Choose **Services → Open in new window → OneDrive** if you prefer a separate window. Selecting an open service from **Services** brings its tab forward. To choose the first service for the next launch, open that tab’s **Settings** and select **Show this service first at launch**.

The tray shows the state of each open service. Use its submenu to sync, cancel, retry or disconnect just that service. Each provider can have one active account. To switch accounts on a service, disconnect that service first. **Quit Gclsync** disconnects all services. Choosing a service or saving settings never starts a connection.

Offline copies, edits and file manager links belong to the account that created them. Gclsync does not mirror files between providers. To copy a file yourself, save a copy outside the synced folders and upload that file to the other service.

- **Google Drive** defaults to **Automatic**. On Connect it checks for Google logins in GNOME Online Accounts. If none are available it starts browser sign-in with a configured client or opens setup. **Web browser** skips account discovery. **GNOME Online Accounts** uses only the desktop login. If Google Drive appears as a removable device, switch off **Files** for Google in Online Accounts while keeping the account signed in. If an existing login needs consent, renew it there or choose browser sign-in explicitly.
- **OneDrive** uses your browser and a [Microsoft desktop application ID](../ONEDRIVE-SETUP.md). Browse and search your own drive, upload, select offline copies, create folders, rename, move or send items to its recycle bin. Cross-drive shortcuts, SharePoint libraries and server-side copies are outside this version’s scope. The Debian package includes `/usr/share/doc/gclsync/ONEDRIVE-SETUP.md`.
- **Dropbox** supports browser sign-in using a public Dropbox app key. Create a scoped app in the [Dropbox App Console](https://www.dropbox.com/developers/apps), choosing Full Dropbox for the entire account or App folder for narrower access. Enable account information read access, file metadata read and write, and file content read and write. Enter the public app key in Settings. On connection, authorize in the browser and paste the returned single-use authorization code. The app uses [OAuth with PKCE](https://developers.dropbox.com/oauth-guide). There is no bundled Dropbox client registration. Alternatively leave the key blank and enter a short-lived scoped API access token in the connection prompt. Never enter an app secret or account password.
- **Nextcloud** uses the HTTPS installation URL, including any installation subdirectory, and your username. For example, enter `https://cloud.example.org/nextcloud`. At connection time use a dedicated app password from your account's security settings. Use a trusted server with a valid TLS certificate. WebDAV, OCS and stable file IDs are required. Availability of search and favourites depends on the server. Gclsync does not expose a Nextcloud delete action because server-side recovery cannot be assumed.

Settings persist the first service to show, Google sign-in method and optional client file path, Microsoft application ID, public Dropbox app key, Nextcloud URL and username, palette and light/dark selection in `$XDG_CONFIG_HOME/gclsync/settings.json` (normally `~/.config/gclsync/settings.json`). Microsoft tokens, Dropbox credentials and Nextcloud app passwords last for the connection and must be supplied again after disconnecting. The app does not save passwords, access codes, OAuth tokens or upload URLs to its settings or activity history.

## Tabs and windows

[See the same services in tabs and separate windows](screenshots.md#tabs-and-windows).

Drag a tab by its service name. Move it left or right to reorder it, or drag it out of a window with several tabs and drop it on the desktop to open a separate window. To bring it back, drop it onto the **tab strip** of another Gclsync window. The empty window closes when you move its last tab. The open folder and any transfers stay with the tab.

If your desktop intercepts the drag, open **Services → Move tab to new window** or select **Move tab to** followed by the destination window’s service names. The move button beside **+** offers the same choices.

| Shortcut | Action |
| --- | --- |
| Ctrl+T | Open the service chooser for a tab. |
| Ctrl+Tab / Ctrl+Shift+Tab | Select the next or previous tab in this window. |
| Ctrl+1 through Ctrl+4 | Select a tab by position. |
| Ctrl+Shift+N | Move the active tab to a new window when this window has several tabs. |
| Ctrl+W | Hide the active tab. On the last tab, close the window. |

**Hiding a tab keeps its connection and transfers running.** Select the service again in **Services** or the tray to bring it back. To disconnect just that service, use its switch. Closing the last visible window without a tray quits Gclsync, with a prompt if a service is connected or working.

### Switching all windows from the tray

On Cinnamon and other panels with direct activation, left-click the Gclsync cloud to minimise all open Gclsync windows. Click again to maximise them together. Right-click opens the menu. **Open Gclsync** brings one window forward without switching tabs. Transfers keep running, and a pending confirmation stays in front. If your panel reserves left-click for a menu, choose **Minimise or maximise all windows** there.

## File views and column widths

[Compare List and Grid with four services open](screenshots.md#list-and-grid).

Use the **List view** and **Grid view** buttons beside Refresh. Grid view uses local file-type icons and the same online metadata as List view. Switching views preserves the selection and makes no download requests. Double-click a file or folder to open it. Right-click, press the menu key or use the three-dot button for actions.

Drag a divider between column names to adjust the widths on either side. With a divider focused, use **Left** or **Right** for eight-pixel steps, or hold **Shift** for one pixel. Double-click a divider, press **Home** on it or use the reset arrow to restore all widths. Wide columns scroll horizontally with their header.

Each service remembers its view and widths in a separate `view-<service>.json` beside `settings.json`. Moving a tab to another window keeps these choices. Offline files use fewer columns. Activity always uses a list.

### Select multiple files and folders

Drag a box from empty space, a gap between Grid tiles or a blank part of a List row. Drag to the top or bottom edge to scroll. Each selected item has a checkmark, and the toolbar shows the total. You can mix files and folders.

| To do this | Use this control |
| --- | --- |
| Add or remove one item | Click its checkbox or Ctrl+click the item. |
| Select a range | Click the first item, then Shift+click the last. |
| Add a range or another box | Ctrl+Shift+click the last item or hold Ctrl while dragging a box. |
| Select the entire folder or search result | Use the header checkbox or Ctrl+A. This includes loaded items behind **Show more**. |
| Clear the selection | Press Esc or click the × beside the count. |

Switching between List and Grid or detaching a tab keeps your selection. Opening another folder, refreshing the listing or disconnecting clears it. Selecting items only uses the current listing. It makes no network requests.

**Download** asks for a local directory. Confirming a folder includes its supported files, empty folders and subfolders. Existing names get a number to avoid overwriting or merging copies. Explicitly selected file shortcuts can be resolved. Folder shortcuts, shortcuts inside folders and unsupported or restricted files are skipped. The result reports skipped items. These are one-time copies. Use **Available offline** separately to keep edits in sync. Cancel and retry on the same connection to pick up unfinished work.

**Move** keeps the selected items together while you browse the same service. Open the destination folder, choose **Move here**, review the names and confirm. **Cancel** dismisses the pending move without changing any files.

**Trash**, **Recycle** or **Delete** asks for confirmation and includes folder contents. The Delete key opens the same prompt. Google Drive supports **Restore** from Trash. OneDrive uses its recycle bin. Dropbox recovery depends on account retention. Nextcloud removal stays disabled because recovery is uncertain.

Right-click a selected item to act on the group. An action is disabled if the service or any selected item disallows it. A move, removal or restore stops at the first error or cancellation. Check **Activity** for the number confirmed and review the refreshed folder before trying again. A request interrupted in transit may still have succeeded.

## Google sign-in without GNOME

On Cinnamon, KDE Plasma or Xfce, you can add Google with a standalone GNOME Online Accounts frontend such as `gnome-online-accounts-gtk`. This uses the same account service as GNOME Settings. Your GNOME account needs Drive permission. Some distributions omit it from the Google consent screen. You can leave **Files** switched off to avoid a separate Drive device.

While connected, Gclsync renews access on the next Drive request when needed, including after sleep. It never wakes the laptop to refresh an idle connection. A revoked grant or missing Drive permission requires your attention.

For sync without the desktop accounts service, choose **Sign in with browser**. You or your administrator must provide a Google Desktop app OAuth client. Gclsync includes no shared Google credentials and runs no hosted login service. It sends authorization and token requests directly to Google. An ordinary website login alone cannot authorize sync.

To use only the website, choose **Open Drive website (no sync)**. Your default browser opens Google Drive and Gclsync stays disconnected.

For details, see [Google setup on Linux](../GOOGLE-SETUP.md) or choose **Settings → Google Drive → Setup help**. The Debian package also installs the guide at `/usr/share/doc/gclsync/GOOGLE-SETUP.md`. Browser and desktop profiles have separate offline files. Sync pending edits with the original profile before switching.

## Appearance and activity

See the [panel menu](screenshots.md#the-panel-menu) and [theme previews](screenshots.md#services-and-appearance).

In **Settings → Appearance**, click a tile to preview the window, menus and panel icon. Choose **Save** to keep it or **Cancel** to revert.

- **Gruvbox** follows the [original medium-contrast scheme](https://github.com/morhetz/gruvbox/blob/master/colors/gruvbox.vim#L78-L230), with faded accents on light surfaces and bright accents on dark ones.
- **Srcery Dark** uses [Srcery’s canonical palette](https://github.com/srcery-colors/srcery-palette/blob/main/palette.json) and [guidance for neutral surfaces and colour accents](https://srcery.sh/resources/#guidelines).
- **Srcery Light (adapted)** is Gclsync’s own light interpretation. It places Srcery black text on bright white and draws its colours from the same palette. Srcery publishes a dark scheme only.
- **ChromeOS** offers light and dark appearances with blue accents.

The four-colour circular arrow inside the cloud is the Gclsync logo. The smaller badge at the lower right shows the status. A minus means disconnected, a tick means ready, a small arrow means working, pause means waiting or disconnecting, and an exclamation mark means a task needs attention.

Hover over the panel icon to see the current operation. Transfers show the file name, bytes transferred and percentage when the size is known. If a transfer stalls, the tooltip keeps the last reported progress. When no work is running, it shows **Idle** and the connected service, **Disconnected**, or an error with retry availability.

During transfers, sync and file operations, the four-colour arrow in the panel turns anticlockwise. The cloud and badge stay still. The arrow stops when the job completes, stalls, fails or is cancelled. If the transfer resumes, so does the animation. With desktop animations disabled, the working badge stays visible without motion.

Panels control the icon size and whether hover text appears. The AppIndicator menu repeats the current status for panels that hide tooltips. The app uses bundled vector frames and removes the animation timer when work stops. The window and launcher logos stay still.

Choose **Open Gclsync** in the tray menu to bring a window forward. The menu can connect, disconnect, open local folders, sync, cancel, retry or quit. While idle, Gclsync runs no periodic remote checks, token-refresh timer or background sync loop. HTTP pools are released after each operation. File monitors exist only for offline copies while connected.

## Browse with your file manager

**Open in file manager** uses the desktop’s default folder handler, such as Dolphin, GNOME Files, Nemo or Thunar. It opens a local, read-only page of temporary references. Double-click a folder link to request its children. A file link offers the available viewing, download and offline actions. References contain random identifiers and expire on disconnect. Copying one copies only the link. Use **Save a copy** for a standalone file.

Use **New** and the item menu to upload, create folders, rename, copy or move. For moves, select **Move to**, open the destination and choose **Move here**. Google supports shared drives, sharing, native editor documents, stars and trash. Other providers display only supported controls. Dropbox deletion is explicitly confirmed and is subject to Dropbox retention.

## Drag and drop

**Upload files and folders.** Drag local files, folders or a mix from your desktop or file manager into List or Grid. Drop on a folder to put them inside it. Drop on empty space or a file to use the current folder. Check the destination banner. You can also choose **New → Upload folders…** or **New → Upload files…**.

Gclsync scans folders locally before asking you to confirm. Review the account, destination, names, file and folder counts, total size and skipped entries. Choose **Upload** to copy the tree, including empty folders. Cancelling this prompt sends nothing. Originals stay on your computer. If a name is already in use, Gclsync asks how to handle it when the upload reaches that item.

**Add to an upload in progress.** Drop the next selection and choose **Add to queue**. The current transfer keeps running while you review it. Each service processes its own queue in order. Each drop keeps the destination you chose, even when another job finishes during the confirmation.

- Click **1 queued** or the current count in the footer to remove a waiting upload. Cancelling a confirmation or removing a waiting job leaves the active transfer alone.
- **Cancel task** interrupts the current job. Approved jobs continue in order. After they finish, **Retry** can resume unfinished work on the same connection. Completed files and folders are skipped. If a folder creation was never confirmed, check the destination before trying again.
- The queue and retry information are held in memory for the current connection. Disconnecting or quitting clears them. A new login starts disconnected.
- Each drop accepts up to 500 top-level items. That limit does not apply to files inside selected folders. Hidden entries inside a folder, symbolic links, special files, temporary Gclsync references and nested filesystems are skipped. A skipped folder counts once. An explicitly selected regular dotfile is allowed. Directly dropped symbolic links are rejected.
- Files are checked again before upload. If the local selection changes, review it and start a new upload. No background watcher is created.

**Download on X11.** On Cinnamon X11, drag the icon or name of a single downloadable file from Gclsync onto the desktop background or an open local folder in Nemo. Follow the transfer in Gclsync. The destination file appears when the transfer completes. The cloud copy stays in place. To choose another name, use **Save a copy…**.

- Use **Download** for multiple items. X11 direct save handles one cloud file per drag. Supported Google editor documents use their export format. Open a shortcut’s target before downloading it.
- Direct save requires Python Xlib (`python3-xlib` on Debian) and an X11 file manager that supports X Direct Save. Use a visible local destination without symlinks. Gclsync automatically numbers copies when a local name is taken. Use **Save a copy…** on Wayland and other desktops without direct save.
- A drag makes a separate copy. Use **Available offline** if you want Gclsync to track subsequent edits.
- The temporary file manager view contains references. Start cloud downloads from Gclsync itself.

## When names match

[See an upload conflict in Gclsync](screenshots.md#upload-conflicts).

For manual uploads, including **New**, drag and drop and queued transfers, Gclsync checks the destination folder when the job runs. A matching name opens a prompt for that item. Check the service, folder, local file and proposed copy name before deciding.

| Choice | Result |
| --- | --- |
| **Keep both** | Upload a separate copy using the name shown, such as `Report (1).pdf`. If that name is taken, the next available number is used when preparing the prompt. A folder gets a separate tree. |
| **Replace** | Update the contents of the single writable online file you reviewed. Its identity and version are checked again before sending. |
| **Skip** | Leave the online item alone and continue with the batch. Skipping a folder skips its entire subtree. |
| **Cancel upload** | Stop this batch. Completed items stay online and the next approved job can proceed. **Retry** checks names again. |

**Replace** is unavailable for folders, shortcuts, Google editor documents, ambiguous matches and items without a usable version or write permission. Gclsync never merges folders during a manual upload. If you choose **Keep both** for a folder named `Photos`, the new tree starts at `Photos (1)` if that name is free. If the target changes while you decide, review the destination before retrying. Another client can still race the final request, particularly on services such as Google Drive that permit duplicate names.

**Downloads keep both copies automatically.** If `Report.pdf` exists, the next downloads become `Report (1).pdf`, `Report (2).pdf` and so on. This applies to **Save a copy**, drag-out downloads, multiple selections and folders. The app takes the first available name when it saves the completed file, even if another download just claimed the original name. Offline sync uses its own version checks and recovery workflow.

## Offline files and recovery

Browsing a folder loads the listing for that folder. Gclsync requests metadata such as names, sizes and modification dates. It does not download the files or open subfolders until you ask. File manager views use temporary references. A browser preview can use additional data in your browser.

| What you choose | What Gclsync downloads |
| --- | --- |
| **Save a copy** or drop a file onto a supported desktop | One copy of that file. Save it outside synced folders to keep it independent. |
| **Available offline** on a file | That file and subsequent changes. Other files in the same folder stay online unless selected separately. |
| **Available offline** on a folder | After confirmation, all supported files in that folder and its subfolders, including future additions. For a few files, open the folder and select those files individually. |
| **Sync now**, **Sync and refresh** or reconnect | New or changed content within existing offline selections. A cancelled folder transfer can resume. Cancelling stops the current transfer and leaves the folder selected. |

If the provider returns a different item or changes a file into a folder, Gclsync stops that offline operation. Refresh and review your selection. **Recover versions** on a folder can download the whole folder again. Gclsync asks for confirmation first.

[See the folder confirmation and recovery screens](screenshots.md#offline-files-and-conflicts)

### Editing offline files

Open **Offline files** and choose **Open offline copy** from the file’s menu. Save your edits in place. For ordinary, writable files, Gclsync checks the remote version before updating the same cloud file.

| What changed | What happens |
| --- | --- |
| You save while connected | After about 2.2 seconds without further file events, Gclsync checks the edit and uploads changed content if the remote version is safe to update. |
| You save while disconnected | The edit stays on this computer. Reconnect to the same account and sign-in method to sync it. |
| Only the online file changed | Reconnect or choose **Sync now** to update the offline copy. |
| Both copies changed independently | Gclsync reports a conflict in **Activity** and leaves both versions in place for review. |
| You delete the local copy | The cloud original stays online. To stop keeping a copy, use **Make online only**. |

**Google Docs, Sheets and Slides** are read-only exports. Edit the original in your browser. Gclsync cannot write a changed export back to a native Google document.

**Offline folders** also track new ordinary files inside them. Those files can upload to the online folder, including a shared folder. New files directly in the top-level offline directory are ignored. Folder shortcuts are skipped, and hidden and temporary files are excluded from new uploads. Use Gclsync for moves and renames.

### Keeping both versions

1. Open **Activity** to identify the conflict. Back up important work before resolving it.
2. In **Offline files**, open the affected file’s menu and choose **Recover versions…**. Check the name and confirm. For a folder, recovery can download the entire tree again.
3. Find your local edit under **Recovered files** in the account menu. If the online version is available, it becomes the synced copy. Compare the two files and merge any changes you want to keep.

**Make online only** verifies that the remote copy is current before removing a clean local copy. For a folder, use this action on the folder you originally selected. Unsynced edits or a changed folder can block removal.

## Failed and interrupted transfers

A missing progress update for about 12 seconds changes the badge and status to waiting. An active transfer can be cancelled from the tray or window. Network reads and sends run outside GTK, use finite timeouts and can be interrupted while the server is unresponsive. The failure banner and **Activity** give the reason. Choose **Retry** for the last transfer or select a pending operation. Up to eight retry entries are held per connection. Multi-file retries skip completed uploads. If an acknowledgement was lost, check the destination before retrying.

| Operation | Retry behaviour |
|---|---|
| Binary downloads | A matching file identity and server version allow an exact byte-range retry. Partial content is held in up to four open, unlinked local files per connection. |
| Google Drive uploads | Query the existing resumable session for its accepted offset and verify the source before continuing. |
| OneDrive uploads | Resume an unfinished session for the same local file at a confirmed server offset. Expired sessions can restart. If the final response is lost, check the destination before retrying. |
| Dropbox uploads | Resume an uncommitted chunked upload of the same unchanged source. Verify offsets and the Dropbox content hash. |
| Nextcloud uploads | New files over 8 MiB use [WebDAV chunking v2](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/chunking.html) where available. Validate the staged prefix and finish with a no-overwrite move. Replacements use conditional PUT to protect the existing revision. |
| Unsupported transfers | Small single-request uploads and Google editor exports restart from the beginning. A changed source, unexpected version or unsafe range can require a fresh operation. |

For OneDrive replacements, Gclsync checks the remote version before sending the final part. Microsoft Graph checks the version when [creating the upload session](https://learn.microsoft.com/en-us/graph/api/driveitem-createuploadsession?view=graph-rest-1.0). A simultaneous edit during the last upload request can still race with your change. Avoid editing the same file on another device while it is uploading.

Retry information is scoped to the live connection. Disconnect and quit release checkpoints. The server can retain incomplete upload sessions until they expire. Gclsync does not contact it during disconnect to remove them. A cancellation cannot undo data already committed on the server.

## Local storage and privacy

User files and the offline index are under `$XDG_DATA_HOME/gclsync`, normally `~/.local/share/gclsync`. Separate account directories contain **Files**, **Recovered** and transfer workspaces. The account index contains account identifiers, labels and email addresses. User permissions and any device encryption protect these local files. Temporary browsing folders live under `$XDG_RUNTIME_DIR`. If Gclsync warns of unexpected files there, copy them to a permanent folder before logout. The activity list is held in memory.

## Error log

Open **Account → Error log…** for the log location and **Open folder** if a log exists. After a crash, look in `$XDG_STATE_HOME/gclsync/errors.log` or the default `~/.local/state/gclsync/errors.log`. Gclsync creates the file only on an error and keeps one previous file named `errors.log.1`. Each file is limited to 128 KiB and readable only by its owner.

Entries include UTC time, application and Python versions, the stage, exception type, operating system error number when available and recent code locations. The logger omits exception text, paths, file contents, account details and credentials. It does not send reports or run a background task. Use **Activity** to see the current session’s user-facing failure details. Review logs before sharing them.

Unhandled Python exceptions, GTK callback errors, worker failures and selected handled errors are covered. A native library crash, a forced process kill or a power loss can prevent Python from recording anything. Check the operating system’s journal or crash reporter in those cases.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| No tray icon | Open Gclsync from Applications and check [panel support](#linux-desktops). |
| Drive appears as a removable device | Run `gclsync --check` using your installed launcher. Check the Google **Files** switch in Online Accounts and look for older mount services. Protect pending work before changing them. |
| A file manager link expired | Reconnect, return to the folder in Gclsync and choose **Open in file manager** again. |
| An edit exists on both sides | Save separate copies before choosing **Recover versions**. Check **Recovered files** in the account menu. |
| The installer found a modified file | Preserve the reported file and review the changes. Use the original XDG directories for updates. |
