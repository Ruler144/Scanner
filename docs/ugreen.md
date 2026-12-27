# Install on a UGREEN DXP4800 Plus

**Prefer not to use SSH?** Follow [Install from the UGREEN Docker app](ugreen-docker-app.md) instead. Use one guide or the other, not both.

About 20 minutes. You install the **simulated demo** first. It makes fake calls, so you can check sign-in, playback and phone access. Nothing contacts your scanner until step 6.

You need UGOS Pro up to date, its **Docker** app installed from App Center, and Tailscale running on the NAS and your phone. UGREEN has a [Tailscale setup article](https://support.ugnas.com/detail/article/en-US/622).

## 1. Open a terminal on the NAS

1. In UGOS, open **Control Panel**, then **Terminal**, and turn on SSH. Menu names can differ slightly between UGOS versions.
2. On your computer, open Terminal (Mac) or PowerShell (Windows). Type the line below with your UGOS administrator name and the NAS address, then enter your UGOS password.

```sh
ssh YOUR_NAME@NAS_ADDRESS
```

## 2. Download Relay

Paste these lines one at a time. The first signs you in as the administrator and asks for your UGOS password again. Relay's files go into a folder no other account can open or change.

```sh
sudo -i
mkdir -m 700 /volume1/relay-app
cd /volume1/relay-app
curl -fL https://github.com/Ruler144/Scanner/archive/refs/heads/main.tar.gz -o relay.tar.gz
tar xzf relay.tar.gz --strip-components 1 --no-same-owner --no-same-permissions
chmod -R go-w .
```

Stay signed in as the administrator for steps 3 to 6. Type `exit` when you have finished.

## 3. Check the NAS

This changes nothing.

```sh
python3 tools/nas.py check
```

Every line should say `OK`. A `FAIL` line says what to fix. A `WARN` about cgroup v2 means the demo works but the real scanner will stay blocked on this NAS. Copy that line into the project chat before connecting the scanner. If `python3` is not found, stop there and report that too.

## 4. Install the demo

Find your NAS's full name in the Tailscale admin console under **Machines**, such as `my-nas.tail1234.ts.net`. HTTPS certificates must be on there under **DNS**. Use your name in this line and keep `:8443`.

```sh
python3 tools/nas.py install --origin https://my-nas.tail1234.ts.net:8443
```

It downloads and builds Relay, then asks for a new passphrase of at least 15 characters. Nothing appears while you type. It then closes the firewall around Relay, tests it and starts the demo.

## 5. Open it on your phone

The installer ends with two `tailscale serve` lines. Run the one that fits. If Tailscale runs in the Docker app, use the one starting with `docker exec`, and replace the first `tailscale` if your container has another name. Then open the address from step 4 on your phone with Tailscale on.

**Before using real recordings, check who can reach it.** Tailscale's default policy lets everyone on your network open every port. If friends use your NAS for Jellyfin or Seerr, limit port 8443 to yourself with the [example policy](deployment.md#configure-the-owner-boundary-first). Never use Tailscale Funnel or router port forwarding for Relay.

## 6. Later: connect the SDS200

Do this only after the demo works on your phone. Give the NAS and the scanner fixed addresses in your router. Close every other app that streams audio from the scanner, because it allows one listener. Remove or avoid all encrypted channels on the scanner itself, since it has no documented way to report them. Read the [hardware checklist](hardware-checklist.md).

```sh
python3 tools/nas.py scanner --scanner-ip 192.168.1.50 --nas-ip 192.168.1.10
python3 tools/nas.py start hardware
```

The first line only saves the addresses. The second applies and tests the firewall, asks for a separate passphrase and your confirmation, and then connects. Demo and real recordings are always kept apart.

## Everyday use

| To do this | Run this in `/volume1/relay-app` after `sudo -i` |
|---|---|
| Start again after the NAS restarts | `python3 tools/nas.py start hardware` or `start demo` |
| Stop, keeping everything | `python3 tools/nas.py stop` |
| Update | Stop, [back up](backups.md), repeat the `curl`, `tar` and `chmod` lines, repeat `install`, then [return to the mode you use](#after-an-update) |

- **Stop from the original installation folder.** A symlink to that folder also works. The command checks both the recorder and the optional worker, even if one already exited. It verifies shutdown and keeps stopped containers and data. If it reports an ownership conflict, check which folder created the project before continuing. The separate Docker app projects use their own controls.
- **After a restart, run the start command.** Firewall rules do not survive a restart. The real scanner mode never starts by itself. The demo does, still blocked from making outgoing connections by its own filter, but without the extra firewall until you run the command.
- **Recordings stop when their space is full.** Nothing is deleted automatically. The installer sets aside up to 50 GiB, about 38 days of nonstop audio, for real recordings. The demo uses 2 GiB. Change it with `--budget-gib` on the `scanner` command.
- Recordings live in `/volume1/relay-data`. Do not share that folder in UGOS.
- Turn SSH off again in Control Panel when you are done.

### After an update

`install` always ends in the demo when Relay was stopped first. **The demo looks healthy but records nothing real.** To go back to recording the scanner:

1. **Only if you use local transcription**, run `python3 tools/deploy.py hardware --ai build`. `install` builds just the recorder, and starting never builds anything, so an old transcription worker would stay in use.
2. Run `python3 tools/nas.py start hardware`. Add `--ai` if you use local transcription. It checks the saved NAS address and the audio port before it stops anything, then tests the firewall again.
3. Open Relay and check that **Simulated traffic** is gone from the top and that the scanner shows **Connected**.
4. If you use transcription, open **Administration** and check that the verified models are listed. Reload every tab that was open before the update.
5. Wait for a real call you are allowed to record. Play it in **History**, then check that **Last finalized this run** in Administration shows its time.

[What was tested, and what still needs your NAS and scanner](nas-review.md)
