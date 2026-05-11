# Hermes IVR / Trial CCaaS - Current Project Context

Last updated: 2026-05-07

## Project Overview

Hermes IVR is deployed on the VPS as `trial-ccaas`. It is a Telegram-controlled outbound call center / IVR system using:

- Asterisk for SIP/RTP telephony.
- PJSIP trunks for outbound calling.
- AMI for originating the agent leg.
- ARI/Stasis for bridge control, recording, hold, DTMF, and call lifecycle events.
- Python bot code under `/opt/trial-ccaas`.

VPS:

```bash
ssh -i ~/.ssh/vps_key root@192.109.200.149
```

Important live paths:

- Bot code: `/opt/trial-ccaas`
- Main bot package: `/opt/trial-ccaas/bot`
- Asterisk PJSIP config: `/etc/asterisk/pjsip.conf`
- Project PJSIP copy: `/opt/trial-ccaas/pjsip.conf`
- ARI dialplan: `/etc/asterisk/extensions_ari.conf`
- Service: `trial-ccaas`
- Bot logs: `journalctl -u trial-ccaas --no-pager --since '10 minutes ago'`
- Asterisk logs: `/var/log/asterisk/messages.log`

## Current Baseline

The live VPS was fully rolled back to this known-working backup:

```text
C:\Users\chris\Desktop\trial-ccaas-working-vps-backup-20260506-173659.tar.gz
/root/trial-ccaas-working-vps-backup-20260506-173659.tar.gz
```

After rollback, one additional fix was required to restore ringing:

- Removed invalid `force_rport=yes` from the `[transport-udp]` section in `pjsip.conf`.
- Kept endpoint-level `force_rport=yes` where valid.
- Deployed the corrected PJSIP config to both `/etc/asterisk/pjsip.conf` and `/opt/trial-ccaas/pjsip.conf`.
- Restarted Asterisk and `trial-ccaas`.
- Manually unloaded `chan_sip.so` because it can bind UDP 5060 and interfere with PJSIP.

Current local repo `tgpy-master` was synced from the same backup and includes the PJSIP transport fix.

## Current Working State

Manual/direct calls are ringing again. The latest confirmed call showed:

- Agent leg INVITE sent through `main-trunk`.
- Provider returned `100 Trying`, `180 Ringing`, and `200 OK`.
- Target leg INVITE sent after the agent answered.
- Provider returned `100 Trying`, `180 Ringing`, and `200 OK` for the target.
- ARI/Stasis added both legs and the live control panel appeared.
- Recording was started when the call connected.

This means the SIP route and PJSIP transport are working again. Current focus is stability and bot/UI cleanup, not major call-flow rewrites.

## Critical Ringing Fix

This Asterisk build rejects `force_rport` on PJSIP transport objects. If this line exists under `[transport-udp]`, the transport may fail to load after restart:

```ini
[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060
external_media_address=192.109.200.149
external_signaling_address=192.109.200.149
; Do not add force_rport=yes here
```

Expected check:

```bash
asterisk -rx "pjsip show transports"
```

Expected result includes:

```text
Transport: transport-udp udp 0.0.0.0:5060
```

If `transport-udp` is missing, outbound calls may fail with no ringing.

## Chan SIP Watch Item

`chan_sip.so` was seen running and binding UDP 5060 after rollback. That conflicts with PJSIP transport behavior.

Check after every Asterisk restart:

```bash
asterisk -rx "module show like chan_sip"
```

Desired state:

```text
0 modules loaded
```

`noload => chan_sip.so` was added to `/etc/asterisk/modules.conf`, but it should still be verified after restarts. If it loads again, unload it:

```bash
asterisk -rx "module unload chan_sip.so"
```

## Direct Call Flow

Direct/manual calls and campaign/IVR mode must stay separate.

Current direct call flow:

1. Agent starts Direct Call from the Telegram bot.
2. Bot validates the target number and loads the agent profile.
3. Bot maps the agent route to a trunk.
4. Bot starts the call with `call_manager.initiate_call()`.
5. AMI originates the agent leg.
6. Agent answers and enters ARI/Stasis.
7. Target leg is originated.
8. Target answers and enters ARI/Stasis.
9. Both legs are bridged, recording starts, and the live control panel is sent.

Direct-call behavior should not depend on campaign state, IVR menu state, lead queues, or DTMF selection.

## Bot Error Seen After Ringing Was Restored

The recent bot error was a Telegram API/network timeout while editing the status message in the Direct Call flow:

```text
telegram.error.TimedOut: Timed out
bot/menus/flows/call_flow.py, line 212, in _call_flow_receive_number
await status_message.edit_text(...)
```

This was not the SIP ringing failure. Logs showed the call continued and connected after the Telegram edit timed out.

Local fix applied on 2026-05-07:

- Added `_safe_edit_text()` in `bot/menus/flows/call_flow.py`.
- Wrapped direct-call status edits so Telegram `TimedOut` and `TelegramError` are logged as warnings.
- The call setup path is no longer allowed to fail just because Telegram cannot edit a status message.

Deploy this file to the VPS before relying on the fix live:

```bash
scp -i ~/.ssh/vps_key bot/menus/flows/call_flow.py root@192.109.200.149:/opt/trial-ccaas/bot/menus/flows/call_flow.py
ssh -i ~/.ssh/vps_key root@192.109.200.149 "cd /opt/trial-ccaas && python3 -m py_compile bot/menus/flows/call_flow.py && systemctl restart trial-ccaas"
```

## Remaining Known Issues

Recording cleanup can log errors on very short calls:

```text
ARI failed to stop recording ... 404 Recording not found
WAV file not found for conversion
Failed to encrypt recording
```

This appears to happen when a call ends very soon after recording starts. The call itself can still be valid. Later hardening should make `recording_manager.stop_recording()` treat missing live recordings or missing WAV files as nonfatal when the call duration is very short.

Hold/resume had a previous issue where hold music could still be heard after resume. Do not rework hold behavior until direct/manual calls stay stable after the rollback baseline.

Campaign / Press-1 / IVR work was rolled back with the full restore. Reintroduce it only after direct/manual calling remains stable. Campaign mode needs its own lead tracking, DTMF capture, confirmation that leads were actually dialed, and bridge-to-agent path. Do not mix campaign state into manual/direct calls.

## Trunks And Routes

Current known trunks:

- `main-trunk` - `45.126.127.37`
- `red-trunk` - `134.209.213.119`
- `black-trunk` - Easyvoipcall route using `108.163.129.54`

Easyvoipcall details to preserve when black route is reworked:

- SIP port: `5060`
- Easyvoipcall signaling/media IPs: `108.163.129.54`, `167.114.117.35`
- Partner signaling/media IP: `108.163.129.54`
- Codecs: G.729, G.711 u/A
- DTMF: RFC2833
- Premium CLI prefix: `#00`
- Required format: prefix + country code + area code + number
- Intended pattern: `#0018xxx`

The rollback restored older dialing behavior. Prefix work for the black route should be reintroduced carefully and tested without affecting `main-trunk` manual calls.

## Useful Validation Commands

Check bot service:

```bash
systemctl is-active trial-ccaas
journalctl -u trial-ccaas --since "10 minutes ago" --no-pager | tail -n 200
```

Check PJSIP:

```bash
asterisk -rx "pjsip show transports"
asterisk -rx "pjsip show contacts"
asterisk -rx "pjsip show endpoint main-trunk"
asterisk -rx "module show like chan_sip"
```

Check recent SIP call history:

```bash
asterisk -rx "pjsip show history" | tail -n 220
```

Healthy manual-call indicators:

- `transport-udp` exists.
- `main-trunk` contact is `Avail`.
- `chan_sip.so` is not loaded.
- SIP history shows `INVITE`, `100 Trying`, `180 Ringing`, and `200 OK`.
- Bot logs show both `type=agent` and `type=target` entering `StasisStart`.

## Operating Guidance

- Keep local `tgpy-master` and VPS `/opt/trial-ccaas` synchronized before and after changes.
- Avoid broad refactors while call routing is being stabilized.
- Do not back up broken states as known-good.
- Before changing campaign or IVR code, confirm manual/direct calls still ring and bridge.
- After any Asterisk restart, immediately verify PJSIP transport and `chan_sip` state.
