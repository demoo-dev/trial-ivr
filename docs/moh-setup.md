# Music on Hold (MOH) Setup Guide

## Problem

The Hermes IVR hold music feature is silent because the MOH directory
`/var/lib/asterisk/moh/` is empty. Asterisk's `musiconhold.conf` is configured
with `mode=files` pointing to that directory, but no audio files are installed.
When an agent presses hold, the target hears silence instead of music.

**Bug Condition**: `directoryIsEmpty("/var/lib/asterisk/moh/")`

## Quick Fix

Run the provided installation script on the VPS with root access:

```bash
sudo bash scripts/install_moh.sh
```

The script will:
1. Check if MOH files already exist (skip if so)
2. Try `apt-get install asterisk-moh-opsound-wav` (Debian/Ubuntu)
3. Fall back to downloading from the Asterisk sounds repository
4. Verify at least one audio file is present
5. Ensure `musiconhold.conf` has a `[default]` class configured correctly
6. Reload the Asterisk MOH module if Asterisk is running

## Manual Installation

### Option A — apt-get (Debian/Ubuntu)

```bash
sudo apt-get update
sudo apt-get install -y asterisk-moh-opsound-wav
```

This installs the Asterisk "opsound" MOH pack in WAV format to
`/usr/share/asterisk/moh/` and typically symlinks or copies files to
`/var/lib/asterisk/moh/`.

### Option B — Download from Asterisk Sounds Repository

```bash
cd /tmp
wget https://downloads.asterisk.org/pub/telephony/sounds/releases/asterisk-moh-opsound-wav-2.11.tar.gz
sudo mkdir -p /var/lib/asterisk/moh
sudo tar -xzf asterisk-moh-opsound-wav-2.11.tar.gz -C /var/lib/asterisk/moh
sudo chown -R asterisk:asterisk /var/lib/asterisk/moh
rm asterisk-moh-opsound-wav-2.11.tar.gz
```

If version 2.11 is unavailable, try 2.03:

```bash
wget https://downloads.asterisk.org/pub/telephony/sounds/releases/asterisk-moh-opsound-wav-2.03.tar.gz
```

### Option C — Custom Audio Files

Place any `.wav` files (8 kHz, 16-bit, mono PCM recommended) into
`/var/lib/asterisk/moh/`:

```bash
sudo cp my-hold-music.wav /var/lib/asterisk/moh/
sudo chown asterisk:asterisk /var/lib/asterisk/moh/my-hold-music.wav
```

Asterisk also supports `.ulaw`, `.alaw`, `.gsm`, `.sln`, and `.sln16` formats.

## musiconhold.conf

The configuration file at `/etc/asterisk/musiconhold.conf` must have a
`[default]` class. The minimum required configuration:

```ini
[default]
mode=files
directory=/var/lib/asterisk/moh
```

- `mode=files` tells Asterisk to read audio files from disk (as opposed to
  `mode=custom` which streams from an external source).
- `directory` points to the folder containing the audio files.

If you modify `musiconhold.conf`, reload the module:

```bash
sudo asterisk -rx "moh reload"
```

## Verification

After installation, verify everything is working:

```bash
# 1. Check audio files exist
ls -la /var/lib/asterisk/moh/

# 2. Check musiconhold.conf
cat /etc/asterisk/musiconhold.conf

# 3. Verify MOH classes are loaded in Asterisk
sudo asterisk -rx "moh show classes"

# 4. Verify files in the default class
sudo asterisk -rx "moh show files"
```

Expected output from `moh show classes`:

```
Class: default
        Mode: files
        Directory: /var/lib/asterisk/moh
```

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `moh show classes` shows no classes | `musiconhold.conf` missing or misconfigured | Create/fix the config and run `moh reload` |
| `moh show files` shows 0 files | No audio files in the directory | Run `install_moh.sh` or manually add files |
| Hold music plays but sounds distorted | Wrong audio format or sample rate | Convert to 8 kHz 16-bit mono WAV: `sox input.wav -r 8000 -c 1 -b 16 output.wav` |
| Permission denied errors in logs | Asterisk user can't read the files | `chown -R asterisk:asterisk /var/lib/asterisk/moh` |

## Related Files

- `scripts/install_moh.sh` — Automated installation script
- `/etc/asterisk/musiconhold.conf` — MOH configuration
- `/var/lib/asterisk/moh/` — MOH audio file directory
- `extensions_ari.conf` — Dialplan contexts (MOH is triggered by the call manager's hold logic)
