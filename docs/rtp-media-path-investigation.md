# RTP Media Path Investigation — main-trunk

## Summary

Investigation of the one-way RTP issue between VPS (192.109.200.149) and provider (45.126.127.37) for the `[main-trunk]` endpoint.

## Findings

### 1. Bridge Type: CONFIRMED OK ✅

`ConferenceManager.create_conference()` calls `self.ari.create_bridge(conf_id)` which defaults to `bridge_type="mixing"`. A mixing bridge forces Asterisk to relay RTP between all participants — it does NOT attempt direct media between endpoints. This is correct behavior for a conference bridge.

### 2. `rtp_symmetric=yes`: CONFIRMED PRESENT ✅

Already configured on `[main-trunk]`. This tells Asterisk to send RTP to the source address/port from which it receives RTP packets, which is essential for NAT traversal. The provider at 45.126.127.37 uses its own IP as the SDP media address (`c=IN IP4 45.126.127.37`), so `rtp_symmetric=yes` ensures Asterisk sends RTP to wherever the provider's RTP actually comes from.

### 3. `direct_media=no`: CONFIRMED PRESENT ✅

Already configured. Ensures Asterisk stays in the media path and does not attempt to redirect RTP directly between endpoints.

### 4. `media_address=192.109.200.149`: ADDED ✅

**This was missing.** Added to the `[main-trunk]` endpoint. This explicitly sets the local RTP address in the SDP `c=` line sent to the provider. Without this, Asterisk might advertise `0.0.0.0` or an internal address in the SDP, causing the provider to send RTP to the wrong destination.

While `external_media_address=192.109.200.149` is set on the transport, the endpoint-level `media_address` provides an explicit override that ensures the correct IP is used in SDP specifically for this trunk's RTP sessions.

### 5. `force_rport=yes` on Transport: ADDED ✅

Added `force_rport=yes` to `[transport-udp]`. This was previously only on individual endpoints. Having it at the transport level provides a safety net for any future endpoints and ensures consistent NAT handling across all trunks.

**Note:** This does NOT change behavior for existing endpoints (red-trunk, black-trunk) since they already have `force_rport=yes` set individually.

## Configuration Changes Applied

```ini
; Transport level — added force_rport
[transport-udp]
force_rport=yes

; main-trunk endpoint — added media_address
[main-trunk]
media_address=192.109.200.149
```

## Preservation Verification

- **Red-trunk**: No changes to endpoint, AOR, or identify sections ✅
- **Black-trunk**: No changes to endpoint, AOR, or identify sections ✅
- **Transport `force_rport`**: Redundant with per-endpoint setting, no behavioral change ✅

## What Requires Live VPS Testing

Full validation of the RTP fix requires live debugging on the VPS. The following commands should be run during a test call through main-trunk:

```bash
# Enable RTP debug to see packet flow
asterisk -rx "rtp set debug on"

# Enable PJSIP SIP message logging to verify SDP content
asterisk -rx "pjsip set logger on"

# Reload PJSIP after config changes
asterisk -rx "pjsip reload"
```

### What to verify during a live test call:

1. **SDP `c=` line in outbound INVITE**: Should show `c=IN IP4 192.109.200.149` (confirms `media_address` is working)
2. **Inbound RTP packets**: `rtp set debug on` should show packets arriving from 45.126.127.37 (confirms provider is sending RTP back)
3. **Bidirectional audio**: Both agent and target should hear each other
4. **RTP port range**: Verify Asterisk is using ports within the configured `rtp.conf` range

### Possible remaining issues if audio is still one-way after these changes:

- **Provider firewall**: The provider at 45.126.127.37 may be blocking inbound RTP from the VPS
- **VPS firewall**: iptables/nftables on the VPS may be blocking inbound UDP on the RTP port range (typically 10000-20000)
- **Codec mismatch**: If the provider doesn't support ulaw/alaw, codec negotiation may fail silently
- **RTP timeout**: If there's a significant delay between SDP negotiation and first RTP packet, the symmetric RTP learning may not trigger

### Firewall check commands:

```bash
# Check if RTP ports are open
iptables -L -n | grep -i "10000\|20000\|udp"

# Check for dropped packets
iptables -L -n -v | grep DROP

# Test UDP connectivity to provider
nc -u -z 45.126.127.37 5060
```
