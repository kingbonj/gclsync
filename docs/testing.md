# Testing and development

[Overview](../README.md) · [User guide](guide.md) · [Screenshots](screenshots.md)

[Run the tests](#run-the-tests) · [Build the Debian package](#build-the-debian-package) · [Check a live account](#check-a-live-account-safely)

## Release checks for 0.7.2

| Check | Result |
| --- | --- |
| Automated tests | All 413 distinct tests passed across unprivileged Linux and graphical Debian sessions. Each environment covered the other’s skips. |
| Debian 13 | A direct upgrade from 0.5.2 to 0.7.2 preserved preferences and a pending offline edit. Launch, desktop integration, diagnostic redaction and removal passed. |
| Per-user upgrade | Updating 0.7.1 to 0.7.2 preserved the test profile, layout and offline edit. On a Debian Cinnamon laptop, all 190 installed application files matched the tested source. |
| Manual transfers | Real Nemo drag gestures and GTK file pickers exercised both directions with simulated cloud data. The laptop checks used temporary files and a simulated account. |

No live cloud writes were used for these release checks. A passed test cannot rule out a simultaneous change by another client during the provider’s final write. [Review the transfer limits](guide.md#failed-and-interrupted-transfers).

## Manual transfer conflicts in 0.7.2

Provider tests simulate responses from Google Drive, OneDrive, Dropbox and Nextcloud. Use an isolated desktop and a test account with synthetic files to repeat these checks.

1. Upload an existing file using the file picker and a drag in both List and Grid. Confirm **Keep both** shows the first available numbered name, **Replace** checks the approved revision and writes to the same file ID, and **Skip** continues with the next file. Verify that **Cancel upload** leaves waiting jobs intact and a retry asks again.
2. Try a folder, a Google document, a read-only item and multiple cloud files with the same name. Verify that none offers **Replace**. Skip a folder and check that its descendants are skipped. Keep a folder and check its contents in the new numbered tree.
3. Change the online revision while deciding. Verify the stale approval sends no replacement and the retry asks again. Repeat with a local edit. Start another upload, queue a matching name and confirm that the second upload sees the first.
4. Leave an upload review open as an earlier job reaches a conflict. The dialog must wait for the review. Cancel a task or disconnect with the conflict open and check that the worker exits without sending data.
5. Download the same file twice to a folder containing the original, using both **Save a copy** and X11 direct save. Check the exact bytes in the original, `(1)` and `(2)` copies. Repeat with simultaneous downloads, an existing directory and a dangling symlink. No path may be overwritten.

## Folder uploads and queue in 0.7.1

The Linux and graphical Debian runs passed 378 distinct tests between them. The four provider adapters were tested with simulated HTTP responses. The Cinnamon pointer tests used Nemo, an isolated desktop and a recording provider. The tests did not write to a live cloud account.

1. In List and Grid, drag a directory containing a nested tree, an empty directory, a zero-byte file, Unicode names and two files with the same basename in different directories. Check the destination and totals. Cancel and verify that no provider request was made. Repeat and approve, then compare paths and bytes.
2. Drop a mix of files and directories onto a folder. Check that hidden children, links and temporary references are counted as skipped. Replace a local file between selection and opening it and verify no replacement bytes are sent.
3. Hold an upload on its second file. Decline another drop, then queue a folder onto a subfolder and a file into the current folder. Verify the count goes from zero to one to two. Release the first upload. Check the order, parent IDs and bytes. The provider must receive a single stream of upload requests.
4. Finish the active job while a confirmation is open. Verify that the new job starts only after approval. Remove a waiting job, interrupt an active job and retry. Check that unrelated jobs survive, completed work is skipped and an unconfirmed folder creation never silently adopts a namesake.

## Multi-selection in 0.7.0

The Linux and graphical Debian runs passed 345 distinct tests between them, including 44 new checks. The Cinnamon pointer tests used 1× and 2× scaling. The tests use simulated files and providers. No live account is needed. The batch download fixtures exercise the Google Drive, OneDrive, Dropbox and Nextcloud adapters with simulated HTTP responses.

1. In List and Grid, drag through several rows or tiles in both directions. Compare the highlighted items, checkmarks and selection count. Check Ctrl+click, Shift+click, Ctrl+A, Esc and the partly checked header. Switch views and detach the tab. Check that none of these steps requests file contents.
2. Select a file and a folder. Cancel the folder download and check for zero file requests. Confirm a second attempt and verify nested content, empty folders and duplicate names. Cancel a transfer and retry on the original connection. Completed copies must be left in place.
3. Choose **Move**, navigate to another folder and cancel. Repeat with confirmation. Verify the provider received only the selected IDs. Try moving a folder into itself and ensure the request is blocked.
4. Check the removal confirmation with a simulated provider. Cancel once and verify there are no changes. Interrupt a confirmed batch after the first acknowledgement. Confirm the count in **Activity**, a refreshed listing and no automatic retry. Verify **Restore** in Google Trash and disabled removal in Nextcloud.
5. Drag a single file by its icon to a supported X11 file manager. Repeat with a checked group and verify that the group stays selected and no single file is silently exported.

## File views and desktop controls in 0.6.3

The unprivileged Linux and graphical Debian runs together passed 301 distinct tests. The desktop tests use simulated accounts. The graphical checks cover per-service layout preferences, list alignment with scrollbars, drag targets, selection, offline files, paging, detached windows and pending dialogs.

For the Cinnamon pointer check, use isolated test accounts and the desktop’s own theme. Repeat with 1× and 2× scaling.

1. Connect a service and drag each divider. Check that each row lines up with the header and that the reset button restores the starting widths.
2. Switch to Grid view, select an item and switch back. Confirm the same item stays selected. Open a folder and go back. Check the test provider recorded only metadata requests.
3. Maximise and restore twice. Detach a tab, minimise it and open it again. Rejoin the tab and check that restoring the window gives it a usable size.
4. With two windows open, left-click the panel icon twice. Both windows should minimise, then maximise. Right-click should open the menu. Check the task switcher shows the Gclsync icon.

## Google Drive renewal in 0.6.2

The unprivileged Linux and graphical Debian runs together passed 286 distinct tests. Each environment skips checks that need the other environment. The Google tests use simulated accounts and clocks. They cover sleep across token expiry, repeated renewal without a replacement refresh token, one authorization retry after HTTP 401, and recovery when renewal fails during an upload or its final verification.

To check a real GNOME account, connect once, browse a folder and leave the connection idle beyond the token lifetime. Refresh the folder without disconnecting. Confirm it loads without another browser prompt. The same check after suspend exercises the Linux sleep clock. Keep tokens, account details and filenames out of test logs.

## Tab and window checks for 0.6.1

The 278 automated tests passed across unprivileged Linux and graphical Debian. The Cinnamon X11 test used pointer and keyboard events to reorder, detach and rejoin tabs twice. It also hid and restored a busy tab. The simulated transfer continued with the same account, credentials and file list. The four-service scenario verified that even identical file names and IDs kept their edits separate. No live cloud accounts were used.

The Debian upgrade test went from 0.3.2 through 0.5.2 to 0.6.1. Launch and shutdown worked after the upgrade. Settings and an unsynced edit survived upgrade and removal.

Use a disposable desktop session and simulated accounts to check [tab controls](guide.md#tabs-and-windows).

1. Open OneDrive alone. Press **Ctrl+T**, select Google Drive and verify it stays disconnected until you choose **Connect**. Selecting Google Drive again should focus the existing tab.
2. Start a transfer. Reorder the tabs, drag one onto the desktop, then drop it back onto the original tab strip. Check that the original folder, transfer and cancel button still belong to the right service and the empty window closes.
3. Repeat with **Ctrl+Shift+N** and **Services → Move tab to**. Switch tabs with **Ctrl+Tab**, hide one with **Ctrl+W** and reopen it from **Services**. Verify that hiding or moving a tab preserves the connection.
4. Disconnect one service and confirm the other stays active. Check the last window with and without a tray. Without a tray, cancelling the quit prompt should leave the window open and transfers running.

## OneDrive and concurrent services in 0.6.0

Run `PYTHONPATH=. /usr/bin/python3 -B tests/multi_scenario.py` in a disposable Cinnamon session with a private desktop bus. It starts OneDrive alone, then adds Google Drive, Dropbox and Nextcloud to the same app. The first two accounts have the same email address, file name and file ID but different contents. The scenario checks selective transfers, independent local edits, file manager routing, cancellation, disconnect, retry state, account indexes and shutdown.

The Microsoft tests use a real loopback callback and simulated token and Graph responses. They cover scoped permissions, expiry, temporary transfer URLs, metadata-only browsing, pagination, version checks, checksums and upload and download resume. No live Microsoft or other cloud account is used. Verify personal and organisational accounts with disposable files before relying on them.

## What was tested in 0.5.2

All 246 distinct automated tests passed across unprivileged Linux and graphical Debian. The checks cover browsing, keeping just one file offline, reconnecting after a sibling changes and refusing a different item or a folder returned in place of a file. The recovery test checks that local edits remain in place. The GTK scenario declined the transfer prompts and checked that no file was fetched.

A simulated 10,000-file account contained 1,000 files in one folder and 9,000 inside its subfolder. The parent listing and file manager view did not read the subfolder. Opening the subfolder made a listing request and fetched no file bodies. Keeping one file offline fetched only that file. Reconnecting after a change to a different file downloaded nothing. A one-time download left the offline selection unchanged. These checks used simulated data, with no live provider account.

In the [offline editing scenario](screenshots.md#offline-files-and-conflicts) a local edit and a simulated cloud edit created a conflict on reconnect. Cancelling recovery preserved the local edit. Completing recovery kept that edit in **Recovered files** and restored the online version to the synced location.

The 0.5.2 Debian package rebuilt byte for byte from the source tree. Upgrading from 0.3.2 through 0.5.1 to 0.5.2 in an isolated Debian 13 session preserved the sample preferences and pending edit. Launch, local error recording and removal also passed. Live cloud authorization and writes remain unverified.

## What was tested in 0.5.1

All 242 distinct automated tests passed across unprivileged Linux and graphical Debian sessions. The combined results cover each environment’s skips. The GTK browser sign-in scenario below passed again using simulated Google responses. The desktop scenario also covered Cinnamon and Nemo, cancellation, disconnect and provider switching.

In a separate network-isolated session, the website-only button launched the registered HTTPS test handler with exactly `https://drive.google.com/`. Gclsync stayed disconnected. No client file read, account discovery, OAuth exchange or sync occurred. Opening **Setup help** made no external request. The Debian package included [the setup guide](../GOOGLE-SETUP.md) and no Google client JSON. Upgrading from 0.3.2 through 0.5.0 to 0.5.1 preserved a sample profile and pending edit through removal. The source archive rebuilt the package byte for byte.

## What was tested in 0.5.0

All 239 distinct automated tests passed across an unprivileged Linux session and an isolated graphical Debian session. Each environment covered the other’s skips. Tests include client file validation, OAuth state and PKCE, rejected callbacks, expiration, sign-in routing, stale requests and separation of offline profiles. The Cinnamon and Nemo scenario below also passed again.

A separate GTK scenario used a real IPv4 loopback socket, a simulated browser and simulated Google responses. It checked startup, choosing a Desktop app client, persistence of the file path, sign-in, Drive listing, on-demand token renewal, cancellation, denied consent, disconnect, unchanged mounts and absence of token data in settings, logs and the account index. A D-Bus monitor observed no requests to GNOME Online Accounts in browser mode. Automatic fallback used a simulated missing service. No real account or Google API was contacted.

A disposable Debian installation upgraded from 0.3.2 through 0.4.0 to 0.5.0. The package checks covered launch, removal and preservation of preferences and a pending offline edit. The archived source rebuilt the same Debian package byte for byte.

## What was tested in 0.4.0

Gclsync was developed for Volmar running Debian Cinnamon. The desktop checks used an isolated Debian 13 environment, Python 3.13 and a simulated cloud account.

| Area | Evidence |
| --- | --- |
| Automated suite | 219 distinct tests passed across two environments. An unprivileged Linux user ran the installer checks and a graphical Debian session ran the GTK checks. |
| Desktop | The Cinnamon XApp tray started disconnected. The test connected to a simulated Drive, opened an actual folder link in Nemo, handled an offline edit, cancelled and retried transfers, and revoked links on disconnect. |
| GNOME Shell | GNOME Shell 48.7 on X11 with the AppIndicator extension displayed the icon, opened the window from the menu and updated a simulated download while the menu stayed open. Without the extension, tray-only startup exited and Alt+F4 quit the standalone window. |
| Xfce | A real Xfce panel displayed the animated SVG, live progress, filenames with markup characters and the menu. Registration survived a late panel and panel restart. A hidden, disconnected instance exited after sustained host loss. |
| KDE | Plasma 6.3.6 on X11 displayed the icon, status and menu. Clicking **Open Gclsync** launched the window. A separate test checked registration and removal with the KDE watcher. Dolphin opened file and folder references with spaces, punctuation and Unicode. These were isolated components without a full KDE login or KWin session. |
| Wayland | Weston with GNOME session settings ran the GTK window without X11 or a tray host. Autostart exited, a second tray invocation did not raise the window, and closing the window quit cleanly. |
| File managers | GIO opened a temporary listing in GNOME Files, Dolphin, Thunar and Nemo. Tests checked reference types, cleanup and the absence of new cloud mounts. Icon rendering varies by file manager. |
| Diagnostics | Real Python process, thread, cleanup and GI callback exceptions produced local records. Tests checked privacy, rotation, unsafe links, clean exits, suppressed cancellations and unavailable storage. |
| Drag and drop (0.3.2) | A regular user in a separate Cinnamon X11 session copied files in both directions between the simulated account and real Nemo windows and desktop icons. The test checked subfolder targeting, original files, exact contents and refusal to overwrite a local edit. |
| Updates | Simulated GitHub requests covered stable version comparisons, redirects, size, checksum, invalid packages, cancellation and retry. GTK controls were exercised while disconnected. |
| Packaging | The Debian package was rebuilt and compared byte for byte. Upgrading from 0.3.2 through 0.3.3 to 0.4.0 in a disposable Debian 13 system preserved a sample profile and offline edit. Launch and removal also passed. |
| Earlier migration checks (0.2.2) | Separate disposable installations of gsync 0.2.0 and ClySync 0.2.1 preserved preferences, account indexes and an edited offline file. The edit reached the simulated provider once. |
| Palettes | The Gruvbox and Srcery icons and window colours were checked against the upstream swatches. Tested text pairs met 4.5∶1 contrast. The cloud outline, arrow and badge symbols met 3∶1 against their fills. |
| Panel tooltip | With the pointer stationary on Cinnamon in 0.3.3, the tooltip updated through connection, progress, a stall, resumption, cancellation, retry availability, an error and disconnection. Tests cover filenames with markup characters, multiple uploads and unknown file sizes. |
| Panel animation | The 0.3.3 Cinnamon panel test displayed all 18 frames in sequence over two full turns. Only the arrow rotates. Tests cover the GTK fallback, reduced motion, cancellation, stall and resume, and removal of the timer while idle. |
| Artwork | All 151 SVGs use the same circular arrow. The icon checks covered 1,932 renders across 14 sizes. The header, settings preview and welcome illustration matched direct SVG rendering at 1× and 2× scale. |

Debian 13’s Ayatana library prints a deprecation warning when it starts. The supported bindings in this environment still registered with the panel. Use window-only mode if the bindings are unavailable.

Live account consent, real uploads, provider-specific server behaviour, physical display quality and power consumption on Volmar still need validation. The short idle check is useful for finding unexpected startup work. It cannot establish a battery-life figure.

## Run the tests

Use a regular desktop user and the system Python from the repository root. The code uses Python 3.10 or newer language and library features. The [installation instructions](../README.md#install) list the application dependencies. Install `python3-cairo` and `python3-gi-cairo` for the rendering tests.

```sh
/usr/bin/python3 -B -m unittest discover -s tests -v
```

The tests use temporary profiles, local socket pairs and simulated provider responses. No cloud credentials are required. Inspect any skips in the output. Root skips the per-user installer tests, and a headless shell cannot run all GTK checks.

To check both display scales, run these commands from a graphical session.

```sh
GDK_SCALE=1 /usr/bin/python3 -B -m unittest discover -s tests -p test_themes.py -v
GDK_SCALE=2 /usr/bin/python3 -B -m unittest discover -s tests -p test_themes.py -v
```

### Desktop scenario

Use a disposable Cinnamon session with its own home directory and session bus. Enable the XApp Status Applet. Quit any running instance in that session before starting the scenario.

```sh
PYTHONPATH=. /usr/bin/python3 -B tests/desktop_scenario.py
```

The default scenario sends a temporary reference directly to the application. To exercise the installed desktop association and Nemo as well, install Gclsync in that disposable profile first. Then run the extended scenario from the checkout.

```sh
sh install.sh
PYTHONPATH=.:tests /usr/bin/python3 -B -c 'from desktop_scenario import run; run(actual_nemo=True)'
```

## Build the Debian package

Run the builder as your ordinary user with Python 3 and `dpkg-deb` installed. The builder uses the version in [the package](../gclsync_app/__init__.py). It writes the package and matching checksum into `dist/` by default.

```sh
/usr/bin/python3 -IB packaging/build_deb.py
(cd dist && sha256sum -c gclsync_0.7.2_all.deb.sha256)
dpkg-deb --info dist/gclsync_0.7.2_all.deb
```

For another version, substitute its filename. Use the same `SOURCE_DATE_EPOCH` and packaging tools for reproducible comparisons. The updater expects a published, stable GitHub release tagged `vX.Y.Z`, a single matching `gclsync_X.Y.Z_all.deb` asset and GitHub’s SHA-256 metadata. Keep the checksum sidecar with the package for manual verification.

## Where to make changes

| Component | Responsibility |
| --- | --- |
| [Desktop installer](../desktop.py) | Per-user launcher, autostart, MIME registration and migration checks |
| [Application](../gclsync_app/app.py) and [actions](../gclsync_app/actions.py) | Tray state, background work, progress, retries and user commands |
| [Client](../gclsync_app/client.py) and [offline store](../gclsync_app/offline.py) | Account separation, file identity, version checks and local recovery |
| [Browser sign-in](../gclsync_app/google_login.py), [callback](../gclsync_app/loopback.py), [Online Accounts](../gclsync_app/goa.py), [Drive](../gclsync_app/drive.py) and [other providers](../gclsync_app/providers.py) | Authentication and cloud operations |
| [Network](../gclsync_app/network.py) and [partial downloads](../gclsync_app/partial.py) | Cancellation, timeouts and safe continuation |
| [Drag and drop](../gclsync_app/drops.py) | Local file lists, drop targets and X11 direct-save gestures |
| [OneDrive](../gclsync_app/onedrive.py) and [Microsoft sign-in](../gclsync_app/microsoft_login.py) | Browser authorization and Microsoft Graph transfers |
| [Upload queue](../gclsync_app/upload_queue.py) and [folder uploads](../gclsync_app/batch_upload.py) | Local review, queued destinations and retry checkpoints |
| [Conflict handling](../gclsync_app/upload_conflicts.py), [numbered names](../gclsync_app/conflict_names.py) and [downloads](../gclsync_app/batch_download.py) | Replacement checks and local copies that preserve existing files |
| [Update checks](../gclsync_app/updates.py) and [Debian builder](../packaging/build_deb.py) | Stable releases, verified downloads and package layout |
| [Panel](../gclsync_app/panel.py) and [diagnostics](../gclsync_app/diagnostics.py) | Host selection, tray lifecycle, error hooks and local logs |
| [File manager links](../gclsync_app/nemo.py) | Temporary local pages, opaque references and cleanup |
| [Themes](../gclsync_app/themes.py) and [icon generator](../make-icons.py) | Palettes and bundled vector artwork |

Rebuild the SVG variants after editing the generator, palettes or master illustration. Review the resulting diff and run the theme tests again.

```sh
/usr/bin/python3 -B make-icons.py
git diff -- gclsync_app/icons
```

## Check a live account safely

1. Use a disposable, unshared folder with a small text file. Keep a separate copy.
2. Start disconnected. Open Nemo and check that Gclsync added no mounted drive.
3. Connect and confirm the expected account. Browse the test folder and make the file available offline.
4. Disconnect, edit the local copy, reconnect and check the server copy. Confirm the edit appears once.
5. Change both copies independently and check the conflict prompt. Preserve each version before testing recovery.
6. Try a larger disposable transfer. Cancel it and inspect the destination before retrying. Check the resulting size and contents.
7. Disconnect and confirm old links cannot reopen the connection.

See [the error log guide](guide.md#error-log) for local diagnostics. When reporting a problem, give the version, provider, desktop, reproduction steps and any redacted error text. Remove account details, private file names, tokens, app passwords and upload-session URLs from public reports.
