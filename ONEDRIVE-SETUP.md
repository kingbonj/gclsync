# Set up OneDrive on Linux

Use OneDrive on its own or alongside Google Drive, Dropbox or Nextcloud. Each service connects separately. Gclsync starts disconnected and keeps files from different services separate. Connecting two services does not copy files between them.

You need a personal Microsoft account or a work or school account with OneDrive, a browser on this computer and a desktop **Application (client) ID**. If your administrator supplies a client ID, skip to [Connect OneDrive](#connect-onedrive). Gclsync does not register an app for you or require a hosted server.

## Register a desktop app

1. In the [Microsoft Entra admin center](https://entra.microsoft.com/), open **Entra ID → App registrations → New registration**. Give the app a name you will recognise on the consent screen. Select the [account type](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) that supports both multiple organisations and personal Microsoft accounts. Select **Register**. If you cannot register apps in your directory, ask your administrator for a compatible client ID.
2. Under **Authentication → Add a platform**, choose **Mobile and desktop applications**. Add `http://localhost` as the [system browser redirect URI](https://learn.microsoft.com/en-us/entra/identity-platform/scenario-desktop-app-configuration#add-a-platform-redirect-uri) and save. Leave out the port. Gclsync chooses a temporary port each time.
3. Under **API permissions → Add a permission → Microsoft Graph → Delegated permissions**, select [`Files.ReadWrite`](https://learn.microsoft.com/en-us/graph/permissions-reference#filesreadwrite) and [`offline_access`](https://learn.microsoft.com/en-us/entra/identity-platform/scopes-oidc#the-offline_access-scope). Save the permissions. These allow Gclsync to read, create, edit and delete your files and renew access while connected. No application-wide permissions or client secret are needed.
4. On **Overview**, copy the **Application (client) ID**. The object ID and directory ID are different values.

## Connect OneDrive

1. For OneDrive alone, select **Settings → OneDrive**. To keep another service open, choose **+ → OneDrive** for a new tab or **Services → Open in new window → OneDrive** for a separate window. Open **Settings** on the OneDrive tab, paste the **Application (client) ID** and save.
2. Select **Connect**. Check the Microsoft account, app name and permissions in your browser before approving. If your organisation requires approval, contact its administrator.
3. Return to Gclsync to browse your own OneDrive. Browsing lists files without downloading their contents. Select individual files to keep offline. To use another service at the same time, open it from **Services** and connect it separately.

Drag the OneDrive tab by its name to reorder it. Drag it out of a shared window onto the desktop to detach it, or drop it onto another Gclsync window’s tab strip to rejoin it. Moving or hiding the tab keeps transfers running. Use the OneDrive switch to disconnect.

Gclsync uses browser sign-in with PKCE. A temporary listener on this computer accepts the sign-in response. If Microsoft reports **AADSTS50011**, check the [redirect URI and platform](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#localhost-exceptions) for the client ID you entered.

Gclsync keeps access and refresh tokens in memory and clears them when you disconnect. Disconnecting leaves your browser signed in and preserves your Microsoft consent. Reconnect to the same OneDrive to sync pending offline edits.
