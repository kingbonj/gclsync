# Gclsync screenshots

[Overview](../README.md) · [User guide](guide.md) · [Testing](testing.md)

These captures show Gclsync 0.3.2 running in an isolated Debian Cinnamon desktop. The account, files and transfer events are simulated. Select a screenshot to open it at full size.

## From login to the first file

At login the tray starts disconnected. Open **Offline files** to work locally, or connect to browse cloud files.

[![Disconnected Google Drive page with Connect Drive and Offline files buttons](screenshots/disconnected.png)](screenshots/disconnected.png)

The availability column distinguishes remote items from copies you can open offline. Here, only **Release notes.txt** has a local copy.

[![My Drive showing online files and an offline copy](screenshots/drive.png)](screenshots/drive.png)

## The panel menu

Right-click the icon to disable the connection, open Nemo, sync offline changes, check GitHub for updates or quit. The menu changes while a task is active.

[![Connected Cinnamon tray menu with Disable Drive, Browse My Drive in Nemo and Sync now](screenshots/tray.png)](screenshots/tray.png)

## Drag and drop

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

The central circular arrow stays the same. The small badge at the lower right shows the current state. The bottom row shows the ready icon at eight native sizes.

[![Icon comparison across the ChromeOS, Gruvbox and Srcery themes, with disconnected, ready, working, waiting and error states](screenshots/icons.png)](screenshots/icons.png)

## Progress and recovery

The footer shows progress and offers a cancel button. If the server stops responding, the waiting state keeps that control available.

| Download in progress | Waiting for the server |
| --- | --- |
| [![A PDF download at 51 per cent](screenshots/transfer.png)](screenshots/transfer.png) | [![Waiting indicator with cancel control](screenshots/waiting.png)](screenshots/waiting.png) |

The failure banner explains what happened. Check the destination before retrying an upload if the server may already have accepted it.

[![Failed download with a server timeout message and a Retry button](screenshots/failure.png)](screenshots/failure.png)

[Read about retry and resume behaviour](guide.md#failed-and-interrupted-transfers)
