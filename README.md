# AccessForge

### Persistent clipboard allowances

SCE-web's **VM Manager → Clipboard Access** configures clipboard access and
optional character allowances separately for client → VM and VM → client. The
AccessForge checks current VM Notes and counts Unicode code points on
**Copy to VM** or when text is retrieved from the VM. The count is persistent
and shared by all logins and workers. Over-limit transfers are dropped in full, without charging
characters or disconnecting the display. Clipboard text is never written to
the accounting database.

The clipboard panel shows remaining characters in both directions. While either
direction has a limit, both automatic sharing switches are disabled. Limited
VM → client transfers require **Get VM text**, followed by **Copy to clipboard**.
**Copy to VM** has a five-second cooldown. Copying and pasting inside the VM,
including repeated pastes of text sent through AccessForge, uses no allowance.
Reusing text already received by the browser uses no additional allowance.

Counts live in `clipboard_usage.sqlite3` under `CHECKOUT_DATA_DIR` (default:
`data` beside the app). Preserve this volume across restarts and share it across
workers for this deployment. SCE-web reads usage with the Proxmox login or API
token used by VM Manager. The credentials need `Sys.Modify` on `/` in the same
Proxmox cluster. The clipboard administration endpoints work even when
account checkout is disabled. SCE-web resets both directions by updating reset
identifiers in VM Notes; changing a limit or signing out does not reset usage.

VMs with no clipboard configuration allow unlimited clipboard access in both
directions, including VMs without an `AccessForge` Notes object. The clipboard
popout explains disabled directions, exhausted allowances, unavailable permissions,
and guest-agent requirements. Explicit disabled settings, malformed policies, or
unreadable configuration deny clipboard sharing. These controls cover the
AccessForge SPICE bridge; native clients and direct Proxmox console connections
have their own policies. Deploy the updated SCE-web and AccessForge code together.

AccessForge signs into the Proxmox VE API and opens browser consoles across your cluster. QEMU VMs automatically use embedded SPICE when their display is SPICE/QXL and clipboard is Default; other VMs use noVNC. Containers use Proxmox's xterm.js terminal. Users do not install a native client.

## Features

- Proxmox login and VM listing, grouped by scenario
- Materials links grouped into category dropdowns with each project's VMs
- Browser SPICE with Re-Fit Window, Ctrl+Alt+Del, and a noVNC fallback
- Pinnable clipboard popout with independent automatic text sharing in each direction and manual transfer controls
- Optional browser-to-VM uploads and VM-to-browser downloads
- Container xterm.js consoles
- Cluster-aware SPICE routing; reconnect resolves the VM's current node
- Existing bulk VM actions and scenario backend resets
- **Restart Selected** gracefully reboots checked, running VMs and containers; stopped guests are skipped

## Requirements

- Python 3.11+ for a local installation, or Docker Compose on the Proxmox Linux host
- A reachable Proxmox API on TCP 8006
- SPICE-enabled VMs (the same prerequisite as native SPICE)
- AccessForge can reach a Proxmox SPICE proxy on TCP 3128; cluster nodes can reach one another's SPICE proxies
- An HTTPS reverse proxy routing `/spice/ws` to the bridge, included in the supplied deployment
- A modern desktop browser; validate your guest workloads in the browsers you support
- For uploads, a working SPICE guest agent; for downloads, an enabled QEMU guest agent and file-read permission (`VM.Monitor` on Proxmox 8, `VM.GuestAgent.FileRead` on Proxmox 9)

No Proxmox packages or patches are required. AccessForge does not change VM display settings. VMs without SPICE/QXL and Default clipboard settings automatically use noVNC.

## Docker Compose deployment

Copy [`.env.example`](.env.example) to `.env` for documented connection settings, optional account checkout, email verification delivery, file transfers, and other deployment options. Replace its host and secret placeholders, then start Compose. Existing shell environment variables take precedence over `.env`.

Alternatively, set deployment values in your shell:

```bash
export PROXMOX_HOST="pve.example.com"
export PROXMOX_REALM="pam"
export VERIFY_SSL="true"
export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
docker compose up --build -d
```

Open `https://<proxmox-host>/`. The supplied Nginx service uses host networking and serves AccessForge on 443. The certs service creates a self-signed certificate if none exists in `certs/`; install a trusted certificate for regular use.

Nginx forwards application traffic to host loopback port 8080 and `/spice/ws` to host loopback port 8081. Docker publishes both ports only on loopback. Do not expose 8081 publicly; users only need HTTPS. Port 3128 remains internal.

Compose sets `PUBLIC_SCHEME=https` so Waitress knows the browser uses HTTPS even though Nginx forwards plain HTTP. Nginx preserves the browser's host and port. Both hostname and IP URLs work; the Proxmox API address entered at login is independent of the browser URL.

The proxy image is pinned to Nginx 1.30.8, which includes the fixes from the
November 18 and 23, 2026 security releases.
[Nginx security advisories](https://nginx.org/en/security_advisories.html)

When upgrading an existing installation, pull the pinned proxy image, rebuild
the app, and recreate the proxy so both the image and configuration are updated.
Restarting the old container alone does not update its image. Recreating the
proxy briefly interrupts HTTPS access:

```bash
docker compose pull nginx-proxmox
docker compose up --build -d proxclient
docker compose up -d --no-deps --force-recreate nginx-proxmox
docker compose exec nginx-proxmox nginx -t
docker compose exec nginx-proxmox nginx -v
```

Verify that the running proxy reports `nginx/1.30.8`, then rerun the vulnerability
scan against the same host and port. Updating this repository alone does not
patch a running deployment.

The Compose configuration defaults `PROXMOX_HOST` to the existing deployment hostname, `arlsouth4.utep.edu`. Override it for other installations. If API access uses an address that cannot reach the SPICE proxy, set `SPICE_PROXY_HOST` to the internal address of a cluster node. Inside Docker, `127.0.0.1` refers to the container, not the Proxmox host.

## Local installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export PROXMOX_HOST="pve.example.com"
export FLASK_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python main.py
```

Use `python main.py` in production behind the reverse proxy too. It starts Waitress on 8080 and an asynchronous SPICE bridge on 8081 in the same process. Running `waitress main:app` or `flask run` alone does **not** start the bridge. Run one application process per deployment; its console grants are held in memory.

The UI is available at `http://localhost:8080`, but browser SPICE requires a same-origin reverse proxy. Use the `/spice/ws` location in `deploy/proxmox.conf` as a reference. When deploying behind an HTTPS-only proxy, set `PUBLIC_SCHEME=https`. `HTTPS_CERT_FILE`/`HTTPS_KEY_FILE` do not enable TLS in Waitress; terminate TLS at the reverse proxy.

## How browser SPICE connects

The SPICE controls drawer includes a **Scrolling** section, collapsed by default, with **Scroll speed** (Very slow, Slow, Normal, Fast), saved in your browser across VMs. Small trackpad movements accumulate into guest scroll steps instead of sending a full step for every browser event. Choose Slow or Very slow to reduce sensitivity.

When opening a VM, AccessForge resolves its current cluster node and reads its current configuration (excluding pending changes). Displays `qxl`, `qxl2`, `qxl3`, and `qxl4` with no `clipboard` override select SPICE. `clipboard=vnc`, other display types, or unavailable configuration select noVNC. Detection uses the signed-in user's permissions; users without `VM.Audit` configuration access fall back to noVNC. The explicit **Use noVNC** link bypasses detection. Clipboard transfer itself still requires a working guest agent.

```text
Browser -- HTTPS/WebSocket --> AccessForge/Nginx
                                  |
                                  +-- API :8006 --> current VM node and SPICE ticket
                                  |
                                  +-- CONNECT :3128 --> cluster SPICE proxy
                                                          |
                                                          +--> target node / VM (TLS)
```

The server requests `/nodes/{node}/qemu/{vmid}/spiceproxy` with the signed-in user's permissions. The returned routing ticket, cluster CA, and certificate subject stay server-side. The browser receives the short-lived SPICE password and an opaque, session-bound WebSocket grant. Each SPICE channel gets its own tunnel.

The bridge verifies the VM server's certificate chain and exact subject using the API-provided cluster CA, even if API `VERIFY_SSL` is disabled. Grants accept new channels for 25 seconds, before Proxmox's 30-second password expiry. AccessForge imposes no fixed login or established-channel age limit. Existing channels stay connected until disconnect or explicit logout. The reverse proxy retains its 60-minute transport inactivity timeouts; these measure gaps in network traffic, not keyboard/mouse inactivity, and WebSocket keepalive traffic normally prevents them on healthy connections. Proxmox still controls its own ticket validity, so API actions and reconnects may require signing in again if the upstream ticket expires; AccessForge does not renew tickets automatically. **Re-Fit Window** obtains fresh SPICE credentials and resolves the VM's current node. Seamless live migration is not supported; use **Re-Fit Window** after migration if the session drops.

The vendored client is pinned in `static/vendor/spice-html5/UPSTREAM.md`; assets are served locally without a CDN. Console controls are tucked into a drawer, opened with the thin bump centered on the left edge of the window. The drawer overlays the display without changing the guest resolution; close it with the bump or press Escape while focused inside it. Connection, power-action, and clipboard errors turn the bump red and add an exclamation badge; open the drawer for details. The badge clears when the reported problems are resolved. The display automatically fits inside the popup while preserving its aspect ratio, including when the guest agent cannot resize the desktop. With an agent connected, AccessForge requests a matching guest resolution when the browser window changes. **Re-Fit Window** reconnects the SPICE session, recalculates the fit, and requests a matching guest resolution. Browser SPICE has upstream feature limits, including multiple displays, USB redirection, and some graphics/video formats; it is not guaranteed to match native-client performance. Keep noVNC available while evaluating your workloads.

## VM power controls

The SPICE drawer includes **Start VM** and **Restart VM**. Restart requests a graceful Proxmox reboot, which applies pending VM configuration changes. Actions use the signed-in user's `VM.PowerMgmt` permission and resolve the VM's current cluster node. The drawer shows task progress and reconnects the console after completion, unless you manually reconnect while the task runs. If an action fails or takes longer than three minutes, check its status in Proxmox before retrying. When connecting to a stopped VM, the display explains that the machine is off and directs you to **Start VM**.

The popup's **Start VM** and **Restart VM** buttons first show a confirmation dialog explaining that the action can take at least 60 seconds. **Cancel** sends no request. Confirming sends the request and starts a shared 10-second cooldown; the buttons stay disabled while the power task is pending.

## Screenshots

Use **Take screenshot** in the controls drawer to download a PNG of the VM display at its full guest resolution, even when the popup is scaled down. The filename includes the VM ID and UTC timestamp. Screenshots are generated locally in the browser and exclude the controls drawer and mouse pointer.

Administrators can control the button per VM in DeployForge under **VM Manager → Clipboard Access**. AccessForge reads the `screenshot` boolean in the `AccessForge` object in Proxmox VM Notes, including during open sessions. VMs without this setting can still use the button.

**Network Activity** in the SPICE controls drawer offers optional received/sent throughput, byte totals, and a miniature graph of the latest 60 samples. It is off by default; the browser remembers your choice. Counters cover existing SPICE WebSocket payloads across all channels, including SPICE uploads, and update once per second without polling Proxmox or parsing traffic. They exclude VM network interface traffic, HTTP file downloads, and WebSocket/TLS overhead. Totals start when enabled and reset on reconnect. Disabling removes the counting callback and update timer.

## Clipboard

Open **Clipboard** with the tab centered on the right edge, or the Clipboard button in console controls. The popout works independently of the controls drawer. **Pin** keeps it beside the VM and refits the display into the remaining space; on narrow windows it docks below the display. The pin preference is remembered in this browser. Closing the panel restores the display space; reopening restores its pinned layout. Sharing requires a running SPICE guest agent inside the VM; users do not install anything on their own computers.

- **Computer → VM:** Enter text in the outgoing text box or click **Paste here**. Click **Copy to VM**, then paste inside the guest application.
- **VM → computer:** copy text inside the VM. If the transfer has a character limit, click **Get VM text** to bring it into the text box. Then click **Copy to clipboard**, or select the text and copy it manually.
- If browser clipboard access is blocked or unavailable, the text boxes still work with normal copy/paste shortcuts. API access generally requires HTTPS and may require browser permission; embedded views can impose additional restrictions.
- Transfers support UTF-8 text, including multiple lines, up to **1 MiB**. Images and files are not supported by this clipboard panel. Large text is reassembled across agent packets.
- **Auto-copy to VM clipboard** shares changes from your computer clipboard while the console window is active. **Auto-copy to my clipboard** copies guest text to your computer clipboard while the window is active, or on return to it. Both switches are independent, off by default, work with the popout closed, and turn off on disconnect/reconnect or guest-agent loss. Automatic sharing updates clipboards; paste normally in the destination application.
- Automatic sharing requires Chrome or Edge with browser clipboard permission and HTTPS (or localhost). In Chrome, use the icon beside the web address → **Site settings → Clipboard → Allow**, reload the console, and re-enable the switch. For a popup without an address bar, change this permission in the main AccessForge tab on the same site. Safari and Firefox require a user action for clipboard access and have no persistent clipboard permission, so the automatic switches are hidden; use the manual controls in the pinned panel. If access is denied or unavailable, the affected switch turns off with a brief status message; manual controls remain available. Without automatic sharing enabled, focusing the VM never reads or overwrites the computer clipboard. Clipboard text is held in console memory, cleared on disconnect/reconnect, and is not saved to browser storage or logged by AccessForge.
- If **Copy to VM** stays disabled, verify the VM's SPICE agent is connected and supports clipboard sharing. No Proxmox host configuration is changed by this feature.

## Material categories

Add an optional `"Material Category"` and `materials` list inside the existing `AccessForge` object in a visible VM's Proxmox Notes, at the same level as `file_upload` and `file_download`:

```json
{
  "Scenario": "network-project",
  "User": "user",
  "Pass": "your-existing-guest-password",
  "AccessForge": {
    "file_upload": false,
    "file_download": false,
    "Material Category": "Network Fundamentals",
    "materials": [
      {"title": "Project instructions", "url": "https://example.com/projects/networking"},
      {"title": "Reference PDF", "url": "https://example.edu/files/reference.pdf"}
    ]
  }
}
```

Extend the existing `AccessForge` object rather than adding a second one, and retain the current credentials and transfer settings. These fields can also live in a separate `AccessForge` JSON object alongside the legacy credential JSON, provided there is only one `AccessForge` object in the Notes.

`Scenario` groups VMs, provides the project heading, and identifies backend reset actions. `Material Category` labels each link's category in the Materials table. Links from visible VMs in the same category are combined and listed together, with one merged category cell spanning their separate material rows. Missing, blank, or invalid categories use `Misc`.

Materials appear in a compact table to the left of each project's VMs, stacking above them on narrow screens. Long lists scroll within the panel, with column headings kept visible; keyboard users can focus the panel to scroll it. Links are collected only from visible VMs in that Scenario and deduplicated by URL within each category, using the title from the lowest-ID VM when duplicated. Only absolute HTTP/HTTPS links are accepted. `title` is optional and defaults to the URL. Links open in a new tab; PDFs and other hosted files follow the destination server's viewing/download behavior. AccessForge does not host or fetch these files, and VM file-transfer switches do not affect these links. Empty or invalid metadata shows no Materials section. Reload the page after editing Notes; **Refresh Status** updates only VM and backend status.

## Account checkout

Set `ENABLE_ACCOUNT_CHECKOUT=true` in AccessForge's environment (Compose forwards it from `.env`) and use a strong, stable `FLASK_SECRET_KEY`. Recreate the app container after changing these values. The sign-in page then links to `/checkout`; `/admin/checkouts` provides administration. After an administrator signs in, a **Checkouts** link appears in the top menu. It is shown only after verifying `Sys.Modify` on `/` in the configured Proxmox cluster and stays hidden for other users. AccessForge owns the published credential pools, secret validation, email verification, assignments, and release. Each SCE-web project has its own checkout pool and a distinct project secret. A user can use the same email to hold one account in each project; entering that project’s secret recovers its existing account. Users can choose **Check out another project** after receiving credentials. The login page’s **Get access** card opens account checkout; signed-in regular users do not see that link in the top menu. This keeps earlier reservations intact and requires the next project’s secret. Account checkout works without SCE-web being online, and AccessForge never calls SCE-web.

Enable `ACCESSFORGE_PLUGIN_ENABLE=1` in SCE-web, then configure an AccessForge administrator connection in its **Credential Checkouts** tab. Select and publish saved project accounts to this server. SCE-web authenticates with an administrator account using HTTPS; AccessForge validates it against its configured Proxmox cluster and requires `Sys.Modify` on `/`. Administrator usernames without a realm default to `@pam`, independently of the user login realm; explicit realms such as `@pve` or `@ldap` are preserved. Publish only credentials provisioned on that cluster. The integration supports password authentication; accounts requiring an interactive MFA exchange cannot be used as saved SCE-web connections. Accounts without administrator permissions cannot access administration.

If browser sign-in succeeds but Checkouts is missing, or SCE-web reports an authentication-related 502, check AccessForge's `/healthz` response for the deployed `host`, `realm`, and `verify_ssl` defaults. This endpoint reports configuration and app liveness; it does not test Proxmox connectivity. Replace the sample `PROXMOX_HOST=pve.example.edu` with the actual Proxmox hostname/IP (without a scheme or path), set `PROXMOX_PORT`, and recreate `proxclient` after changing `.env`. A browser connection to another host does not grant administration of the configured cluster. The public AccessForge certificate and SCE-web's certificate-verification checkbox cover SCE-web → AccessForge; AccessForge's `VERIFY_SSL` covers its separate connection to Proxmox. Administrator validation reports safe TLS, timeout, connection, upstream-server, and invalid-response diagnostics without including credentials or raw upstream bodies.

Visit `/admin/checkouts` and sign in using the existing Proxmox login. The administrator chooses a published pool, sets a project secret of at least eight characters, chooses whether email verification is required, enables checkout, and selects accounts to make available. Publishing alone does not enable checkout. The same page supports manual email assignment, release, and removal of unassigned accounts. SCE-web administrators can use its Credential Checkouts tab to request status, set the project secret and checkout/email-verification policy through **Checkout settings**, and relinquish selected accounts through **Accounts → Relinquish**. AccessForge remains the source of truth and never calls SCE-web.

Users enter their name (1–120 characters), email, and project secret at `/checkout`. The name is saved with the assignment, and recovery keeps the original name. Existing assignments without a name gain one on recovery. Required verification uses an eight-digit email code that expires in ten minutes and allows six incorrect attempts. A matching email recovers its existing account rather than consuming another. With verification disabled, the shared project secret and the email alone are sufficient to claim or recover credentials. Logging out does not release assignments. The result page offers copy controls and **Sign in** using this AccessForge server's configured Proxmox connection. Signed-in users with a current assignment also see **Relinquish account**. Its confirmation warns that they will lose all their work and access; accepting disables AccessForge access, releases the assignment, closes registered AccessForge SPICE connections, and signs them out. The password and VM contents are unchanged. Credentials and project secrets are not saved in browser storage or Flask session cookies; responses disable caching.

Email delivery belongs to this AccessForge server:

```dotenv
ENABLE_ACCOUNT_CHECKOUT=true
FLASK_SECRET_KEY=<strong-stable-secret>
CHECKOUT_SMTP_HOST=smtp.example.edu
CHECKOUT_SMTP_PORT=587
CHECKOUT_SMTP_FROM=accounts@example.com
CHECKOUT_SMTP_USER=accounts@example.com
CHECKOUT_SMTP_PASSWORD=<smtp-password>
CHECKOUT_SMTP_SSL=0
```

SMTP uses verified TLS: port 587 with STARTTLS by default, or `CHECKOUT_SMTP_SSL=1` and port 465 for implicit TLS. Required verification fails closed when SMTP is unavailable. SMTP is not needed for pools with verification disabled.

Both **AccessForge → Checkouts** and **SCE-web → Credential Checkouts → Checkout settings** configure the same per-project checkout restrictions, enforced by AccessForge:

- **Allowed email formats:** up to 50 patterns, one per line, such as `*@utep.edu` or `user?@example.com`. Matching covers the full email address, ignores case, and supports `*` for any text and `?` for one character. Any listed pattern may match; blank allows any valid email. These rules also apply before sending verification email.
- **Allowed checkout IP networks:** up to 50 IPv4/IPv6 CIDRs, one per line. Any listed network may match; blank allows any network. Addresses use the same trusted-proxy handling as checkout audit records.
- **Active checkouts per subnet:** limits concurrent assignments from a source subnet in this project. `0` disables the limit. Separate IPv4 and IPv6 prefix lengths define the grouping (defaults `/24` and `/64`); these also define the grouping for subnet delays. Relinquishment frees a slot. Existing assignments with unknown historical IPs cannot be counted against a subnet.
- **Global delay / Subnet delay (seconds):** minimum time between successful new account checkouts across the project or within a source subnet. Both rules must pass; `0` disables each delay. The maximum configurable delay is 604800 seconds (seven days). Successful checkout history remains effective after relinquishment, so releasing an account does not bypass a delay.

Defaults leave these restrictions off. Settings persist in the checkout database and survive publication from SCE-web. Limits are checked atomically with account assignment, including after email verification. Recovering an existing assignment does not consume another slot, advance a delay, or change its original checkout IP, but still requires an allowed email and source network. Administrator manual assignments bypass these checkout restrictions. When an IP-based rule is enabled and the source address is unavailable, account checkout is rejected. AccessForge returns a clear error for denied email/network rules or a full subnet, and the remaining wait in seconds for delays. Settings changes invalidate outstanding email challenges.

Checkout and relinquishment timestamps and client IP addresses remain available after an assignment is released. Both admin tables display the current checkout name alongside the email. Release clears the current name and email; the persistent events table retains the name with the checkout/release history. The admin table and SCE-web status API expose the latest timestamp/IP values. Recovery of an existing assignment does not overwrite its original checkout time or IP. Administrator releases also record their completion time and IP. Existing records keep their original assignment time; unknown historical IPs display as unavailable.

Client IPs normally use the socket peer. Set `CHECKOUT_TRUSTED_PROXIES` to comma-separated proxy IPs/CIDRs to accept `X-Real-IP` from those peers only. Other forwarded headers are ignored. The supplied Nginx ingress overwrites `X-Real-IP`, and Compose trusts loopback plus its Docker bridge range while exposing the app port only on host loopback. For custom networking, set the actual proxy CIDRs and keep the application port private.

Assignments and encrypted published credentials persist in `CHECKOUT_DATA_DIR/account_checkout.sqlite3`, defaulting to `data/` beside the application. Compose mounts `./data` at `/app/data`; the `checkout-data` initialization service prepares its ownership for the non-root application user (UID/GID 1000) before the app starts. Existing data stays in the same host directory. Back up this directory and `FLASK_SECRET_KEY` together. SQLite transactions prevent simultaneous users receiving the same account. A published Proxmox username belongs to one pool per AccessForge server. Admin status APIs omit passwords and project-secret hashes.

Checkout access is enforced **within AccessForge**. Keep the underlying Proxmox accounts enabled and restrict direct Proxmox UI/API access with your firewall. Account checkout and relinquishment require no management API token; the old `CHECKOUT_PROXMOX_API_TOKEN` setting is ignored. AccessForge rejects sign-in for an On-Demand account without an assigned email, even if its Proxmox credentials are valid. Accounts outside the checkout pool use regular Proxmox sign-in. Managed accounts cannot bypass the assignment rule by selecting another spelling of the Proxmox host.

**Accounts → Relinquish** is available to administrators in both AccessForge and SCE-web. Users can also relinquish their own signed-in assignment after confirming the work-loss warning. Relinquishment clears the email/name, records the release time and IP, signs the user out, and revokes the assignment's AccessForge sessions and SPICE connections. It disables further AccessForge access and checkout until an administrator chooses Enable. Failed local releases preserve the assignment for retry. Proxmox login state, passwords, and VM contents are unchanged. Previously issued upstream tickets and existing external/noVNC console connections can remain active until expiration or disconnection.

Administrator authentication still checks the administrator's current Proxmox session and `Sys.Modify` on `/`. Checkout Enable, Disable, Mark, assignment, and release operate on AccessForge's state without modifying Proxmox users. Password changes performed explicitly through the legacy password-reset API still require the administrator's Proxmox permissions. AccessForge does not store a publishing administrator password for login management; older saved login-management passwords are ignored.

To prepare released accounts in SCE-web, save their desired passwords in Configuration and apply them through **VM Manager → Users & Access → Set Credentials to Current List**. Choose **Credential Checkouts → Accounts → Enable** when ready. Enable refreshes AccessForge's saved credential copy and enables checkout eligibility, without resetting the Proxmox password. Unassigned On-Demand accounts display **Available (awaiting checkout)**: their AccessForge login remains blocked until assignment. The API reports `login_scope: "accessforge"`, `login_disabled: true`, and `awaiting_checkout: true` for that state. Explicitly disabled or relinquished accounts display **Disabled** and remain unavailable until Enable. **Accounts → Disable** supports unassigned accounts; assigned accounts must first be relinquished. Publishing alone never re-enables access, and changed source credentials cannot replace an assigned account.

**Accounts → Remove** deletes an unassigned account's checkout record and stored credential. Relinquish an active assignment before removing the account. Once removed, the account can use regular Proxmox sign-in through AccessForge. AccessForge retains the checkout history. SCE-web's Refresh reads AccessForge state and keeps the credential type saved in SCE-web.

The supplied `deploy/proxmox.conf` requires a valid AccessForge session for `/proxmox/`, `/api2/`, and its other raw Proxmox proxy paths while checkout is enabled. The Proxmox cookie must match that session; alternate authorization tokens are rejected. These locations use Nginx `auth_request` against `/api/internal/proxmox-access` and check assignment/session validity before forwarding HTTP requests or opening console WebSockets. Existing WebSockets are not reauthorized on each frame. Recreate/reload Nginx after updating the deployment; custom ingress configurations must apply the same gate. Restrict direct Proxmox ports separately using the firewall.

## VM file transfer

Students use AccessForge to upload local files to their assigned VMs.
Administrators use **SCE-web → VM Manager → Guest Files → Push** for
provisioning, copying files to several guests, or placing files at explicit
guest paths. [SCE-web guest file transfers](https://github.com/raistlinJ/SetupCyberExercises-web#guest-file-transfers)

### Student uploads in the SPICE console

1. Open your assigned VM in AccessForge's embedded SPICE console.
2. Open **Console controls → File Transfer** and choose files under **Send
   files from this computer to the VM**.
3. Keep the console connected until the status confirms the file was sent.
   The SPICE guest agent chooses the destination in the VM. The limit is
   1 GiB (1,024 MiB) per file.

The console batches up to 32 SPICE agent packets into one WebSocket message
when enough agent tokens are available. The bridge can write an approved
upload batch to the guest tunnel together. In a protocol test, a 64 KiB chunk
used two WebSocket writes for 33 SPICE packets. Actual upload time depends on
the connection, SPICE token availability, and guest performance.
[SPICE protocol](https://www.spice-space.org/spice-protocol.html)

To deploy the update, run `docker compose up --build -d proxclient` from the
AccessForge checkout and reopen existing SPICE consoles. Batching uses the
existing transfer settings.

### Enable console transfers

Set `ENABLE_VM_FILE_UPLOAD=true` for browser uploads or
`ENABLE_VM_FILE_DOWNLOAD=true` for downloads in Compose or the Compose `.env`
file. Recreate `proxclient` after changing those settings. Both default to
`false`. With both off, the drawer shows **File Transfer — Disabled**. The
legacy `ENABLE_VM_FILE_TRANSFER` switch supplies the default for either
direction without its own setting.

Both directions also require an explicit per-VM policy in Proxmox Notes, managed by SCE-web:

```json
{"AccessForge": {"file_upload": true, "file_download": false}}
```

Global Compose switches are the final authority: VM notes cannot enable a globally disabled direction. Missing, duplicate, malformed, or unreadable policy disables transfers. The console session response controls the popup's enabled controls. Downloads reread the policy before every file chunk. The SPICE bridge inspects client messages, checks policy before upload starts and periodically during upload traffic (a one-second recheck interval), and closes the connection if the policy denies transfer. A modified browser client cannot bypass this by re-enabling the file input. Reconnect after changing an initially disabled upload policy to enabled.

SCE-web manages VM policies through its existing Proxmox connection and does not need this app's URL or contact it. Its controls and arrows show VM policy; actual transfers still require the corresponding global Compose switch here. `GET /api/file-transfer/capabilities` exposes the global upload/download booleans for diagnostics. This policy governs AccessForge transfers; grant VM-note editing only to users authorized to change the policy. Clipboard text and external clients with their own Proxmox access are separate capabilities.

### Console downloads

Downloads use Proxmox's QEMU guest-agent `file-read` API. Enable the QEMU guest agent in the VM's Proxmox options, install and start it inside the guest, and grant the AccessForge login file-read permission (`VM.Monitor` on Proxmox 8; `VM.GuestAgent.FileRead` or `VM.GuestAgent.Unrestricted` on Proxmox 9). Enter an absolute path *inside the guest*, such as `/home/user/report.txt` or `C:\Users\user\report.txt`. The guest agent must be able to read that file. Proxmox may run it with elevated guest privileges, so grant file-read permission only to users authorized to retrieve guest files.

AccessForge first requests 1 MiB chunks using Proxmox's newer `count`, `offset`, and `decode` parameters; downloads are limited to 1 GiB (1,024 MiB) on nodes that support them. If the node rejects those parameters with HTTP 400, AccessForge retries the older `file`-only API, which reads the whole file at once and is limited to 16 MiB. A larger file on an older node produces a size-limit error instead of a partial download. File data is held in the browser until the download starts and is not stored by AccessForge. [Proxmox guest-agent API](https://github.com/proxmox/qemu-server/blob/master/src/PVE/API2/Qemu/Agent.pm), [Proxmox file-read compatibility changes](https://lore.proxmox.com/pve-devel/20260226123122.60418-1-info@ebner-markus.de/), [SPICE file transfer](https://www.spice-space.org/api/spice-gtk/SpiceFileTransferTask.html).

If a download fails, confirm the VM is running, the QEMU guest agent is enabled and responding, the absolute path exists inside the guest, and the login has the permission above. For a browser `502`, inspect the upstream status with `docker compose logs --since=10m proxclient | grep -E 'agent/file-read|VM file-read failed'` on the AccessForge server. AccessForge logs the Proxmox HTTP status while redacting the requested path and file contents. A `403` indicates a permission problem; an upstream `400` is retried through the older API; another upstream error should be checked against the QEMU guest agent and Proxmox logs on the node hosting the VM.

The upload switch hides the upload control. The download switch hides the download control and blocks AccessForge's file-read route when false. Neither switch changes Proxmox or the guest agent's own file-transfer policies.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `PROXMOX_HOST` | `127.0.0.1` in Python | Cluster API entry point; Compose has a deployment-specific default |
| `PROXMOX_PORT` | `8006` | API port |
| `PROXMOX_REALM` | `pam` | Login realm |
| `VERIFY_SSL` | `false` | Verify the API certificate; enable with a trusted certificate |
| `FLASK_SECRET_KEY` | `change-me-now` | Set a strong secret for signed sessions |
| `PORT` | `8080` | Waitress listener |
| `PUBLIC_SCHEME` | `http` in Python, `https` in Compose | Browser-facing scheme for origin validation and generated URLs; does not enable TLS in Waitress |
| `SPICE_PROXY_HOST` | Signed-in session's Proxmox host | Internal cluster SPICE entry point |
| `SPICE_PROXY_PORT` | `3128` | Internal SPICE proxy port |
| `SPICE_BRIDGE_HOST` | `127.0.0.1` | Bridge bind address; Compose sets `0.0.0.0` inside the container |
| `SPICE_BRIDGE_PORT` | `8081` | Bridge listener; update Nginx too if changed |
| `ENABLE_VM_FILE_UPLOAD` | `false` | Show the browser-to-VM upload control when `true` |
| `ENABLE_VM_FILE_DOWNLOAD` | `false` | Show the VM-to-browser download control and enable the file-read route when `true` |
| `ENABLE_VM_FILE_TRANSFER` | `false` | Legacy fallback for either direction without its own setting |
| `LOG_LEVEL` | `DEBUG` in Python, `INFO` in Compose | Application logging |
| `ACCESSFORGE_MAX_LOGS` | `10000` | Successful browser sign-in events retained on disk. Set to `0` to keep only the latest session details per account. |
| `DEBUG_HTTP` | `false` | Verbose upstream HTTP debugging; leave off in normal use |
| `DEFAULT_THEME` | `pokemon` | Dashboard theme |

AccessForge records successful browser sign-ins in `sign_ins.sqlite3` under `CHECKOUT_DATA_DIR`. The latest session is stored per Proxmox address and realm-qualified account and survives event pruning. `ACCESSFORGE_MAX_LOGS` applies across all sign-in events on this AccessForge instance. The event history is pruned after each successful sign-in. SCE-web reads the latest sessions using the Proxmox credentials from VM Manager.

AccessForge dashboard and SPICE console pages check in every 45 seconds while a browser session is open. VM Manager displays **Active** if a session checked in within the past 150 seconds. The **Signed-in** column shows the latest session range after it ends. An explicit logout records the end time. If the browser stops checking in, the range ends at the last check-in. After upgrading, reload an already-open AccessForge page to begin tracking its session if the Proxmox ticket is still valid. Session ranges are captured for new sign-ins.

## Permissions and security

- VM listing requires `VM.Audit` on the relevant VM paths; opening consoles requires `VM.Console`.
- SPICE session creation requires the signed Flask session, a console CSRF token, and the matching request origin.
- WebSocket connections require that same signed session and origin, plus a short-lived grant. The browser cannot choose the bridge's TCP destination.
- Limits: 128 console sessions per process, 8 per login ticket, and 16 channels per console.
- SPICE response bodies are redacted from application logs. The Nginx WebSocket route disables access logging so grant URLs are not recorded. Preserve this behavior in any additional proxy.
- Use HTTPS, a strong `FLASK_SECRET_KEY`, and verified API TLS for production.

## Endpoints

- `GET/POST /login` — authenticate against Proxmox
- `GET /` — VM list and console launcher
- `GET/POST /open` — automatically selects VM SPICE/noVNC from display and clipboard settings, or container xterm.js; `console=novnc` explicitly selects the VM fallback
- `GET /console/spice/<vmid>` — browser SPICE console
- `POST /api/spice/<vmid>/session` — authorized, fresh SPICE connection details
- `POST /api/spice/<vmid>/power` — start or gracefully restart a VM
- `GET /api/spice/<vmid>/power-task` — poll a signed, session-bound power task
- `POST /api/spice/<vmid>/file-read` — read a bounded VM file chunk using QEMU guest-agent permission; disabled by default
- `/spice/ws` — WebSocket route served by the bridge through Nginx
- `GET /logout` — close SPICE sessions and clear login cookies
- `GET /healthz` — application health and basic configuration

## Troubleshooting and validation

- **`ModuleNotFoundError: No module named 'cryptography'` (or `websockets`):** the container image is missing the new dependencies. Compose bind-mounts the source, so pulling new code or restarting the container can load the new code while keeping the old Python packages. Rebuild and recreate the app; a restart alone does not install dependencies:

  ```bash
  docker compose build --no-cache proxclient
  docker compose up -d --force-recreate proxclient
  docker compose exec proxclient python -c "from cryptography import x509; from websockets.asyncio.server import serve; print('SPICE dependencies OK')"
  ```

  The Dockerfile now fails on installation errors and verifies application imports during the build. If the build fails, resolve that error before recreating the container.
- **Permission denied for `/app/data`:** this is a container filesystem permission problem, independent of Proxmox/PAM privileges. Update Compose and run `docker compose up -d --build proxclient` so `checkout-data` prepares the dedicated bind mount before startup. For an older Compose file, repair only the checkout directory from the AccessForge project root with `sudo mkdir -p data`, `sudo chown -Rh 1000:1000 data`, and `sudo chmod 700 data`, then recreate the app. Do not change ownership of the entire project or run the application as root. For custom mounts or user mappings, grant the actual app UID access to `CHECKOUT_DATA_DIR`.
- **SCE-web cannot connect to AccessForge:** enter the AccessForge HTTPS base URL in SCE-web's **Connection** dialog. If AccessForge uses a self-signed certificate, uncheck **Verify SSL certificates** there or install a certificate trusted by the SCE-web server. Accepting the certificate in your browser does not trust it in SCE-web's container. AccessForge's `VERIFY_SSL` instead controls its connection to Proxmox. Other connection failures require checking DNS, the HTTPS port, and reachability from the SCE-web container. Linux sudo access does not grant Proxmox API privileges; checkout administration requires `Sys.Modify` on `/` on AccessForge's configured cluster.
- **Bridge unavailable:** use `python main.py` and confirm the 8081 listener starts. Rebuild the Docker image after dependency changes.
- **Invalid request origin:** for the supplied HTTPS ingress, confirm `PUBLIC_SCHEME=https` in the app container and reload the current Nginx config, which preserves the public host/port. Waitress strips untrusted forwarding headers by default; this deployment sets its URL scheme explicitly. The browser origin must match the application's public scheme, host, and port, not the Proxmox API hostname entered at login. After updating Compose, recreate the app to apply environment changes.

  If it persists, reproduce once and run `docker compose logs --since=2m proxclient`. The `SPICE origin rejected` warning shows `expected` (the address Flask sees) and `received` (the browser's Origin), without session credentials. A scheme mismatch means checking the running container's `PUBLIC_SCHEME` and browser URL; a host/port mismatch means checking each reverse proxy's Host forwarding. A missing or `null` Origin requires checking browser/iframe restrictions. Keep the origin check enabled. The startup log includes the effective public scheme; `git pull` alone does not update a running Python process or recreate its environment.
- **`PermissionError` in `socket.socketpair()` during startup:** a container/host policy may deny the Unix socket pair used internally by Python's event loop. The bridge automatically falls back to a loopback TCP pair for internal wakeups; its temporary listener closes immediately. This requires no privileged mode, security-profile changes, or additional published port. Update the source and recreate/restart the app to pick up the fix. If loopback TCP is also denied, startup now reports an event-loop initialization failure instead of claiming that port 8081 could not bind; check the host's policy/audit logs for the denied operation.
- **WebSocket fails:** reload Nginx with the new `/spice/ws` route; verify AccessForge can reach the configured proxy on 3128 and that inter-node 3128 is allowed. Working API access on 8006 alone does not prove this.
- **VM unavailable:** check that it is running, its display supports SPICE, and the user has `VM.Audit` and `VM.Console`. Try the noVNC link.
- **TLS tunnel failure:** verify API access is reaching the intended cluster and the target node's SPICE certificate matches the returned cluster CA/subject. The bridge does not bypass TLS verification.
- **Unexpected protocol mismatch:** the client uses this message when a connection closes before the SPICE handshake finishes; it does not establish a SPICE version incompatibility. Update the bridge to include the signed routing ticket in the CONNECT `Host` header, which Proxmox requires. If the error persists, inspect app logs for `SPICE tunnel failed` or `Proxmox SPICE CONNECT rejected (HTTP ...)`. Only the HTTP status is logged, not routing tickets or response bodies.
- **Resizing does nothing:** verify the guest SPICE agent is installed and running. AccessForge does not install guest software.
- **Upload is disabled.** Check the global upload switch and the VM's Upload
  policy in SCE-web. Open the embedded SPICE console and confirm the guest
  agent is connected. Reopen the console after enabling a previously disabled
  upload policy.
- **Upload is slow.** Reopen the console after deploying the batching update.
  Use **Console controls → Network Activity** to see sent throughput while
  transferring. The counters include console traffic across all SPICE channels.
- **Kali/Xfce receives a preferred size but stays at the old resolution:** check `xrandr` inside the guest. If the mode marked `+` matches the browser request while the connected output header still shows a different active size, the SPICE request reached the guest but its X11 session did not apply it. Some QXL versions omit the usual `*` active mode marker. `xrandr --output Virtual-1 --auto` applies the preferred size once (use the connected output name shown by `xrandr`). For automatic updates on this guest, copy the two `scripts/spice-xfce-follow-display.sh` and `scripts/install-spice-xfce-follow-display.sh` files into the guest, run `sh install-spice-xfce-follow-display.sh`, then log out and back in. The helper checks QXL's preferred mode once per second and applies it only when the preferred mode changes, so manual resolution changes are left alone until the next browser resize. This is an opt-in guest workaround; the browser cannot force Xfce to apply a mode after the guest ignores a SPICE monitor request.
- **After migration:** click **Re-Fit Window** to look up the VM's new node.

Run the automated suite:

```bash
pip install pytest
python -m pytest -q
```

The suite tests console selection, permissions, migration lookup, grant validation, and real WebSocket-to-CONNECT-to-TLS binary relay using a local simulated proxy. It does not measure real guest performance. Before rollout, test a VM on the AccessForge node, a VM on another node, keyboard/mouse input, guest resizing, reconnect after migration, noVNC fallback, and a container xterm.js session.

An optional browser test runs the actual client against a simulated SPICE guest. It covers RSA ticket authentication, drawing, keyboard and mouse input, reconnect, two-way clipboard transfers, and verifying that an upload spanning several chunks arrives intact. The test simulates clipboard permissions to keep the system clipboard untouched.

```bash
pip install playwright
playwright install chromium
RUN_BROWSER_TESTS=1 python -m pytest tests/test_spice_browser.py -q
```

Alternatively, set `PLAYWRIGHT_CHROMIUM_PATH` to an existing Chrome/Chromium executable.
Set `PLAYWRIGHT_BROWSER=firefox` or `PLAYWRIGHT_BROWSER=webkit` to run the same test in those engines after installing them with `playwright install firefox webkit`.

Protocol edge cases (message fragmentation, selection handling, size limits, and agent disconnects) can also be tested without a browser:

```bash
node --test tests/spice_clipboard.test.mjs tests/spice_clipboard_sync.test.mjs
```

## License

An application license has not yet been specified. The vendored spice-html5 source retains its upstream copyright notices and `COPYING` / `COPYING.LESSER` files; see its `UPSTREAM.md` for provenance.
