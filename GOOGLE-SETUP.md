# Set up Google Drive on Linux

**You configure Google access.** Gclsync starts disconnected. It does not create a Google Cloud project, register OAuth clients, supply shared Google credentials or run a sign-in server on the internet. You can sync through an existing desktop account or a Google OAuth client you or your administrator provide. You can also use the Drive website without enabling sync.

| What you want | How to set it up |
| --- | --- |
| Sync using GNOME | In **Settings → Online Accounts**, add Google. In Gclsync, select **GNOME Online Accounts** or **Automatic** and click **Connect Drive**. |
| Sync using Cinnamon, KDE Plasma, Xfce or another desktop | Use a GNOME Online Accounts frontend such as [gnome-online-accounts-gtk](https://packages.debian.org/trixie/gnome-online-accounts-gtk) where available. Add Google there, then connect as above. Gclsync cannot read KDE’s native Online Accounts store. |
| Sync through a web browser | Choose **Sign in with browser**. Supply a trusted Google **Desktop app** OAuth client as described below. The browser must run on the same computer. |
| Use the website only | Choose **Open Drive website (no sync)**. Your browser opens [Google Drive](https://drive.google.com/) using its normal sign-in. Gclsync stays disconnected and has no access to the browser session. |

## Using GNOME Online Accounts

You can skip the Google Cloud project and client file if your GNOME account already has Drive permission. The [desktop accounts service](https://help.gnome.org/users/gnome-help/stable/accounts-add.html.en) handles authorization. Use **GNOME Online Accounts…** in the Gclsync account menu to open the installed settings app. If you see an extra Drive device in your file manager, switch off **Files** for Google there while keeping the account signed in. Gclsync does not need a cloud mount.

In **Settings → Google Drive**, **Automatic** checks for an existing GNOME login only when you connect. If none is available, it looks for a client file and starts browser sign-in if one is present. Otherwise it opens setup. Select **GNOME Online Accounts** to restrict normal connections to that service, or **Web browser** to skip desktop account discovery.

**If Google has not granted Drive access**, check whether the Google consent page offers Drive. Some GNOME Online Accounts builds [omit the Drive permission](https://discourse.gnome.org/t/google-drive-in-gnome-50/34417/7). A working calendar login or a **Files** switch alone cannot add that permission. If available, use a Drive-capable GNOME Online Accounts frontend to renew the same account and approve Drive. Otherwise use the browser method below. Avoid switching profiles while you have unsynced edits.

## When access tokens expire

Leave Gclsync connected. The next Drive request renews access when needed, even after the laptop sleeps. Gclsync does no scheduled sign-in or token polling while idle. You can leave **Files** off.

- **GNOME Online Accounts** manages the refresh credential in the desktop keyring. Gclsync asks GNOME for a usable access token when the cached one has 90 seconds or less left. The GNOME account can also supply a token when you connect again after restarting Gclsync.
- **Browser sign-in** renews access during the current connection when 60 seconds or less remain, provided Google issued a refresh token. Disconnecting or quitting clears the in-memory credentials, so the next connection requires browser sign-in.

If the network drops during renewal, restore connectivity and choose **Retry** while still connected. After an HTTP 401, Gclsync asks for authorization again only once per request. If Google revokes access or your administrator requires another sign-in, renew the account through the original sign-in method. Renewing an access token cannot add a missing Drive permission.

## Using browser sign-in for sync

1. Use a Google OAuth **Desktop app** client you control or one supplied by a trusted administrator. If an administrator already installed one, skip to step 3. For a personal client, follow [Google’s credential setup guide](https://developers.google.com/workspace/drive/api/quickstart/python) through the Desktop app step. Enable the Drive API, configure consent, add your account as a test user if required, and download the JSON. Skip the Python sample. No hosted backend is required.
2. Keep the JSON in a private local folder outside synced files. Choose **Settings → Google Drive → Web browser → Choose JSON…**, select the file, then save. Gclsync remembers the path. Never share this file in a bug report or commit it to source control.
3. Select **Connect Drive**. Check the account, app name and permissions on Google’s page. Grant access only if you trust the client. Gclsync requests [full Drive access](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) to browse and edit existing files. Return to Gclsync when prompted. **Cancel** stops sign-in. If three minutes pass, reconnect to try again.

**Reset** clears the selected path. If no path is selected, Gclsync checks `$XDG_CONFIG_HOME/gclsync/google-client.json` (normally `~/.config/gclsync/google-client.json`) and then `/etc/gclsync/google-client.json`. Use a regular local file without symbolic links. A web app key, service account, API key or saved browser session cannot substitute for an installed-app client.

Gclsync uses [desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app) with PKCE. It sends sign-in and token requests directly to Google using the supplied client. The temporary callback listens only on a random port at `127.0.0.1` during sign-in. Gclsync keeps tokens in memory, renews them on demand and discards them on disconnect. Disconnecting does not revoke the grant at Google.

## Switching sign-in methods

Offline files stay with their original method. The account menu lists browser and desktop profiles separately, even for the same email address. Sync pending edits with the original profile before switching. Select files to keep offline again in the new profile.
