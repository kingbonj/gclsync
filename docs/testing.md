# Testing and development

[Overview](../README.md) · [User guide](guide.md) · [Screenshots](screenshots.md)

## What was tested in 0.2.2

Gclsync was developed for Volmar running Debian Cinnamon. The desktop checks used an isolated Debian 13 environment, Python 3.13 and a simulated cloud account.

| Area | Evidence |
| --- | --- |
| Automated suite | 170 distinct tests passed across two environments. An unprivileged Linux user ran the installer checks and a graphical Debian session ran the GTK checks. |
| Desktop | The Cinnamon XApp tray started disconnected. The test connected to a simulated Drive, opened an actual folder link in Nemo, handled an offline edit, cancelled and retried transfers, and revoked links on disconnect. |
| Upgrades | Separate disposable installations of gsync 0.2.0 and ClySync 0.2.1 preserved preferences, account indexes and an edited offline file. The edit reached the simulated provider once. |
| Artwork | The icon checks covered 504 renders across 14 sizes. The header, settings preview and welcome illustration matched direct SVG rendering at 1× and 2× scale. |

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

## Where to make changes

| Component | Responsibility |
| --- | --- |
| [Desktop installer](../desktop.py) | Per-user launcher, autostart, MIME registration and migration checks |
| [Application](../gclsync_app/app.py) and [actions](../gclsync_app/actions.py) | Tray state, background work, progress, retries and user commands |
| [Client](../gclsync_app/client.py) and [offline store](../gclsync_app/offline.py) | Account separation, file identity, version checks and local recovery |
| [Google sign-in](../gclsync_app/goa.py), [Drive](../gclsync_app/drive.py) and [other providers](../gclsync_app/providers.py) | Authentication and cloud operations |
| [Network](../gclsync_app/network.py) and [partial downloads](../gclsync_app/partial.py) | Cancellation, timeouts and safe continuation |
| [Nemo links](../gclsync_app/nemo.py) | Temporary local pages, opaque references and cleanup |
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

When reporting a problem, give the version, provider, desktop, reproduction steps and any redacted error text. Remove account details, private file names, tokens, app passwords and upload-session URLs from public reports.
