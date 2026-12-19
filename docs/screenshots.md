# Gclsync screenshots

[Overview](../README.md) · [User guide](guide.md) · [Testing](testing.md)

All screenshots use simulated accounts and files. Select any image to see it at full size. The first two views and the upload conflict dialog show **Gclsync 0.7.2**. Earlier captures illustrate the selection controls, other desktops, themes and transfer states.

[List and grid](#list-and-grid) · [Upload conflicts](#upload-conflicts) · [Queued uploads](#drag-and-drop) · [Tabs and windows](#tabs-and-windows) · [Google sign-in](#google-sign-in-on-any-desktop) · [Offline files](#offline-files-and-conflicts) · [Linux desktops](#linux-desktops) · [Themes](#services-and-appearance) · [Transfers](#progress-and-recovery)

## List and grid

Gclsync 0.7.2 on Cinnamon with Gruvbox Dark at 2× scale. All four services are open. In **My Drive**, seven items are online only and **Release notes.txt** is available offline.

[![List view of Google Drive, with OneDrive, Dropbox and Nextcloud also connected](screenshots/overview-list.png)](screenshots/overview-list.png)

In Grid, a folder and three files are selected. The toolbar offers **Download**, **Move** and **Trash** for this selection. [Learn how to switch views or resize columns](guide.md#file-views-and-column-widths).

[![Four selected items in Grid view with a selection toolbar and four service tabs](screenshots/overview-grid.png)](screenshots/overview-grid.png)

### Selecting and moving items

The following examples show the controls introduced in 0.7.0. [List view](screenshots/list-view.png) and [Grid view](screenshots/grid-view.png) use the same selection.

Drag across rows to select them, then tick a folder to add it. The toolbar shows the total and the available actions. [How selection works](guide.md#select-multiple-files-and-folders).

[![Selection box crossing three List rows](screenshots/drag-box.png)](screenshots/drag-box.png)

[![A folder and three files checked in the selection column](screenshots/selection-list.png)](screenshots/selection-list.png)

Switching to Grid keeps the same four items checked.

[![Four checked tiles and a partly selected header checkbox](screenshots/selection-grid.png)](screenshots/selection-grid.png)

Choose **Move**, browse to the destination and select **Move here** to review the items before confirming.

[![Move here and Cancel above the destination folder](screenshots/selection-move.png)](screenshots/selection-move.png)

## Tabs and windows

Use [OneDrive on its own](../ONEDRIVE-SETUP.md) or add another service with **+**. These examples show the 0.6.1 tab controls on Cinnamon.

[![OneDrive browsing online files](screenshots/onedrive.png)](screenshots/onedrive.png)

Drag a tab left or right to change the order. Each tab has its own connection, folder and transfer controls.

[![OneDrive and Google Drive as tabs in the same Gclsync window](screenshots/tabs.png)](screenshots/tabs.png)

Drag a tab onto the desktop to detach it. Drop it on the other window’s tab strip to bring it back. You can also use the [menu or keyboard shortcuts](guide.md#tabs-and-windows).

[![Google Drive and OneDrive in separate Gclsync windows](screenshots/together.png)](screenshots/together.png)

## Google sign-in on any desktop

Gclsync starts disconnected. [Set up Google Drive](../GOOGLE-SETUP.md) with GNOME Online Accounts or a Google Desktop app OAuth client you or your administrator supply. **Open Drive website (no sync)** uses your normal browser session and leaves the app disconnected.

[![Gclsync on first launch with Connect Drive, Offline files and website-only access](screenshots/disconnected.png)](screenshots/disconnected.png)

| Automatic sign-in | Browser sign-in |
| --- | --- |
| [![Automatic checks desktop accounts before a local client](screenshots/google-options.png)](screenshots/google-options.png) | [![Selecting a Google Desktop app client in Settings](screenshots/google-settings.png)](screenshots/google-settings.png) |
| [![Setup help explaining two sync options and website-only access](screenshots/google-help.png)](screenshots/google-help.png) | [![Welcome screen with Web browser selected](screenshots/google-login.png)](screenshots/google-login.png) |

## From login to the first file

Browsing a folder loads its listing. In this account only **Release notes.txt** has a local copy. To download a file once, choose **Save a copy** and save it outside any synced folder.

[![My Drive showing seven online-only items and one file available offline](screenshots/drive.png)](screenshots/drive.png)

## Offline files and conflicts

Choosing **Available offline** on a folder includes supported files in every subfolder and future additions. For individual files, cancel the folder prompt, open the folder and select only the files you want.

[![Confirmation before downloading the whole Camera uploads folder](screenshots/folder-confirmation.png)](screenshots/folder-confirmation.png)

Here, **Release notes.txt** changed both locally and online. **Activity** explains the conflict. Open the file’s menu in **Offline files** to recover the two versions.

| Offline copy | Conflict in Activity |
| --- | --- |
| [![File menu with Open offline copy and Make online only](screenshots/offline.png)](screenshots/offline.png) | [![Activity shows both copies changed and neither was overwritten](screenshots/activity.png)](screenshots/activity.png) |
| **Recover versions** | **Keep both versions** |
| [![Recover versions in the conflicting file’s menu](screenshots/conflict.png)](screenshots/conflict.png) | [![Confirmation before saving the local edit to Recovered files](screenshots/recover-file.png)](screenshots/recover-file.png) |

[How sync and recovery work](guide.md#editing-offline-files)

## Linux desktops

This Wayland session has no tray. The account menu and window controls remain available. On Xfce, the title and first menu row update during a transfer.

| Window on Wayland (Weston) | Transfer on the Xfce panel |
| --- | --- |
| [![Gclsync disconnected in a native Wayland window](screenshots/wayland.png)](screenshots/wayland.png) | [![Xfce tray reporting a download at 51 percent](screenshots/xfce-transfer.png)](screenshots/xfce-transfer.png) |

GNOME Shell with the AppIndicator extension showed live progress in the menu. These three Wayland file managers opened the same two local Gclsync references. On this setup GNOME Files used a generic document icon.

| GNOME Shell menu | Dolphin |
| --- | --- |
| [![GNOME Shell with a simulated download at 64 percent](screenshots/gnome-transfer.png)](screenshots/gnome-transfer.png) | [![Dolphin with temporary Gclsync links](screenshots/dolphin.png)](screenshots/dolphin.png) |
| **GNOME Files** | **Thunar** |
| [![GNOME Files with two Gclsync references](screenshots/nautilus.png)](screenshots/nautilus.png) | [![Thunar with a read-only Gclsync file and folder](screenshots/thunar.png)](screenshots/thunar.png) |

The KDE Plasma panel shows the current connection state above **Open Gclsync**.

[![KDE Plasma tray menu while disconnected](screenshots/plasma-menu.png)](screenshots/plasma-menu.png)

## The panel menu

Hover over the icon to check progress without opening Gclsync. The tooltip updates while the pointer stays in place.

| Transfer in progress | Connected and idle |
| --- | --- |
| [![Download tooltip showing the filename and 51% progress](screenshots/hover-active.png)](screenshots/hover-active.png) | [![Idle tooltip for Google Drive](screenshots/hover-idle.png)](screenshots/hover-idle.png) |

Use the panel menu to disconnect, open your default file manager, sync offline changes, check GitHub for updates or quit. The menu changes while a task is active.

[![Connected Cinnamon tray menu with Disable Drive, Browse My Drive in file manager and Sync now](screenshots/tray.png)](screenshots/tray.png)

## Upload conflicts

In this 0.7.2 example, **Release notes.txt** already exists online. **Keep both** is the default and proposes **Release notes (1).txt**. **Replace** updates the reviewed online file. Downloads automatically take the next available number. [Review the choices for files and folders](guide.md#when-names-match).

[![A manual upload paused for a decision about Release notes.txt](screenshots/upload-conflict.png)](screenshots/upload-conflict.png)

## Drag and drop

This 0.7.1 capture shows the local review before upload. In this Cinnamon example a folder and a file will go into **Camera uploads**. The review shows the total size, subfolder count and skipped entries.

[![Folder upload review on a simulated Google Drive account](screenshots/folder-upload.png)](screenshots/folder-upload.png)

One transfer is at 62% and one job is waiting. Choose **Add to queue** to append a new selection. **Cancel** dismisses this prompt and leaves the existing work in place.

[![Reviewing another upload while the current one continues](screenshots/upload-queue.png)](screenshots/upload-queue.png)

Here the highlighted folder and bottom banner confirm that **Camera uploads** will receive the file. A confirmation dialog follows the drop. To download a file, drag it from Gclsync to an ordinary Nemo folder or to the Cinnamon desktop on X11.

[![A file being dragged onto Camera uploads with the destination banner visible](screenshots/drag-upload.png)](screenshots/drag-upload.png)

[Drag-and-drop instructions and limits](guide.md#drag-and-drop)

## Browsing with Nemo

Gclsync creates temporary links for the current folder. In this example, opening **Camera uploads** requests the next listing. Copying a link does not download its contents.

[![Nemo showing a local My Drive folder containing temporary Gclsync links](screenshots/nemo.png)](screenshots/nemo.png)

*The Elevated Privileges banner comes from the isolated test environment. Install and run Gclsync as your ordinary desktop user.*

## Services and appearance

Choose a service and preview the colours before saving. The Nextcloud address and username below are examples.

[![Settings showing Nextcloud and the six light and dark palettes](screenshots/settings.png)](screenshots/settings.png)

Compare the same folder in each [Gruvbox and Srcery appearance](guide.md#appearance-and-activity). Srcery Light is Gclsync’s adaptation of the dark scheme.

| Light | Dark |
| --- | --- |
| [![My Drive in Gruvbox Light](screenshots/gruvbox-light.png)](screenshots/gruvbox-light.png) | [![My Drive in Gruvbox Dark](screenshots/gruvbox-dark.png)](screenshots/gruvbox-dark.png) |
| [![My Drive in the Srcery Light adaptation](screenshots/srcery-light.png)](screenshots/srcery-light.png) | [![My Drive in Srcery Dark](screenshots/srcery-dark.png)](screenshots/srcery-dark.png) |

| Dropbox in Srcery Dark | Nextcloud in Gruvbox Light |
| --- | --- |
| [![Dropbox session sign-in screen](screenshots/dropbox.png)](screenshots/dropbox.png) | [![Nextcloud app password sign-in screen](screenshots/nextcloud.png)](screenshots/nextcloud.png) |

The arrow inside the cloud turns anticlockwise while Gclsync works. The cloud and the small status badge stay still. When progress stalls, the arrow stops and the badge changes to pause.

[Preview the moving panel icon in all six themes](screenshots/busy.png)

The bottom row below shows the ready icon at eight native sizes.

[![Icon comparison across the ChromeOS, Gruvbox and Srcery themes, with disconnected, ready, working, waiting and error states](screenshots/icons.png)](screenshots/icons.png)

## Progress and recovery

The footer shows progress and offers a cancel button. If the server stops responding, the waiting state keeps that control available.

| Download in progress | Waiting for the server |
| --- | --- |
| [![A PDF download at 51 per cent](screenshots/transfer.png)](screenshots/transfer.png) | [![Waiting indicator with cancel control](screenshots/waiting.png)](screenshots/waiting.png) |

The failure banner explains what happened. Check the destination before retrying an upload if the server may already have accepted it.

[![Failed download with a server timeout message and a Retry button](screenshots/failure.png)](screenshots/failure.png)

[Read about retry and resume behaviour](guide.md#failed-and-interrupted-transfers)
