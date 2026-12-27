# Install from the UGREEN Docker app

No SSH and no commands on the NAS itself. You paste one file into the Docker app, sign in to Tailscale, and choose a passphrase. You start with the **simulated demo**. Nothing contacts your scanner until the last section.

You need UGOS Pro up to date, its **Docker** app from App Center, and Tailscale on your phone or computer. Menu names can differ slightly between UGOS versions. This was rehearsed on an ordinary Docker host, not on a UGREEN NAS.

## 1. Prepare Tailscale

1. Open the [DNS page](https://login.tailscale.com/admin/dns) of the Tailscale admin console. Note your tailnet name, such as `tail1234.ts.net`.
2. On the same page, turn on **MagicDNS** and **HTTPS Certificates**. Certificate names are public, so anyone can learn that a device called `relay` exists on your tailnet. They cannot open it.

## 2. Paste the demo

1. In UGOS, open **Docker**, then **Project**, then **Create**. Name the project `relay` and keep the suggested folder.
2. Paste all of [relay-demo.yaml](../nas/relay-demo.yaml) into the Compose editor.
3. Change one line near the top. Put your tailnet name in place of `YOUR-TAILNET.ts.net`, for example `https://relay.tail1234.ts.net`.
4. Click **Deploy**. Two containers appear, `radio` and `tailscale`.

## 3. Connect it to your Tailscale

1. Open **Container**, then `relay-tailscale-1`, then its **Log**.
2. Find the line starting with `https://login.tailscale.com/a/`. Open it in your browser and approve the device. The link works for half an hour. If it has expired, restart the container and use the new one.
3. On the [Machines page](https://login.tailscale.com/admin/machines), check that the new device is called `relay`. If it says `relay-1`, an older device has that name. Remove the old one and rename this one.
4. In the menu of that device, choose **Disable key expiry**. Otherwise Relay goes offline after some months until you approve it again.

## 4. Choose your passphrase

1. Open **Container**, then `relay-radio-1`, then **Terminal**, and open a new one with `/bin/sh` if it asks.
2. Type this and press Enter.

```sh
python -m radio setup
```

3. Enter a new passphrase of at least 15 characters, twice. Nothing appears while you type.

This terminal is inside Relay's own container, not on your NAS. Relay opens no web page at all until this step is done. Never put the passphrase in the pasted file.

## 5. Open it

With Tailscale on, open your address from step 2 on your phone. The first visit can take a minute while the certificate is made.

**Before using real recordings, check who can reach it.** Tailscale's default policy lets every member of your tailnet open every device. People you only shared the NAS with cannot see `relay`, because it is a device of its own. If others are members, limit `relay` to yourself, as in this [example policy](deployment.md#configure-the-owner-boundary-first) with port 443. Relay still asks everyone for the passphrase. Never turn on Tailscale Funnel or router port forwarding for Relay.

## 6. Later: connect the SDS200

Do this only after the demo works on your phone.

1. Give the NAS and the scanner fixed addresses in your router. Close every other app that streams audio from the scanner, because it allows one listener.
2. Remove or avoid all encrypted channels on the scanner itself. It has no documented way to report them. Read the [hardware checklist](hardware-checklist.md).
3. Open the `relay` project in the Docker app, stop it, and replace the whole file with [relay-scanner.yaml](../nas/relay-scanner.yaml).
4. Change the four lines at the top: your Relay address, the scanner's address, the NAS's address, and `"no"` to `"yes"`. That last one is your statement that the scanner holds only traffic you may record.
5. Deploy, then repeat step 4 of this guide. The scanner has its own passphrase and its own recordings. Tailscale stays signed in.

If `relay-radio-1` keeps restarting, its log says why. `Cannot verify radio cgroup v2` means this NAS cannot enforce Relay's limits, and the real scanner stays blocked. The demo still works.

## Everyday use

| To do this | Do this in the Docker app |
|---|---|
| Stop or start | Stop or start the `relay` project. Everything is kept. |
| After a NAS restart | Nothing. Relay returns by itself, with its firewall. |
| Update | Deploy the project again. It downloads the newest tested Relay. If the file itself changed, paste the new one first and change the same lines. |
| See why something failed | Open the container's **Log**. |

- **Never delete the volumes** `relay-demo-data`, `relay-scanner-data` or `relay-tailscale`. The recordings live there, not in a shared folder. If the app offers to delete volumes with a project, say no.
- **Recordings stop when their space is full.** Nothing is deleted automatically. The scanner may use 50 GiB, about 38 days of nonstop audio, and always leaves 10 GiB of the NAS free. Change both in the pasted file.

## How this differs from the SSH installer

| Protection | [SSH installer](ugreen.md) | Docker app |
|---|---|---|
| Relay cannot reach your NAS, home network or the internet | Firewall rules on the NAS | The demo's network has no way out. With the scanner, a small `gate` container holds the same rules. |
| Only the scanner can send audio | Firewall rules on the NAS | The same rule in the gate |
| After a NAS restart | Rules are gone until you run a command | Rules return first. Relay tests them and refuses to start without them. |
| Web page | On the NAS itself, shared by your existing Tailscale | No NAS port at all. Its own Tailscale device. |
| Check of the NAS before installing | Yes | **No.** A NAS that does not qualify shows an error in the log instead. |
| Tested backup and restore tool | Yes | **No.** [The backup tool](backups.md) needs SSH. Without it, a failed disk or deleted volume loses the recordings, so do not let this be your only copy of anything important. |
| Local transcription | Optional | **Not included** |
| Source of the program | Built on your NAS from the source | Built from the same source by GitHub and downloaded. You trust GitHub's build and your GitHub account. |

Two containers have more access than Relay itself. `tailscale` can use the internet and your home network, as any Tailscale app can. `gate` may change the firewall of its own small network, not of the NAS. Both run Tailscale's official image, pinned to one exact version, and neither can open the recordings on disk. As in the SSH install, the web page passes through Tailscale on the NAS, which handles its encryption.

Do not run both installs with the scanner at once. They would compete for its single audio session.
