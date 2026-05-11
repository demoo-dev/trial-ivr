#!/usr/bin/env bash
# =============================================================================
# install_moh.sh — Install Asterisk Music on Hold (MOH) audio files
# =============================================================================
#
# This script ensures that the Asterisk MOH directory (/var/lib/asterisk/moh/)
# contains audio files so that hold music plays audibly when a channel is
# placed on hold.
#
# It tries two approaches:
#   Option A: apt-get install asterisk-moh-opsound-wav (Debian/Ubuntu)
#   Option B: Download WAV files from the Asterisk sounds repository
#
# After installation it verifies musiconhold.conf has a [default] class
# configured with mode=files and directory=/var/lib/asterisk/moh.
#
# Usage:
#   sudo bash scripts/install_moh.sh
#
# Requirements: 1.4, 2.4
# Bug Condition: directoryIsEmpty("/var/lib/asterisk/moh/")
# =============================================================================

set -euo pipefail

MOH_DIR="/var/lib/asterisk/moh"
MOH_CONF="/etc/asterisk/musiconhold.conf"
ASTERISK_SOUNDS_URL="https://downloads.asterisk.org/pub/telephony/sounds/releases"
SOUNDS_PACKAGE="asterisk-moh-opsound-wav-2.11.tar.gz"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

log_info()  { echo "[INFO]  $*"; }
log_warn()  { echo "[WARN]  $*"; }
log_error() { echo "[ERROR] $*" >&2; }
log_ok()    { echo "[OK]    $*"; }

check_root() {
    if [[ $EUID -ne 0 ]]; then
        log_error "This script must be run as root (or with sudo)."
        exit 1
    fi
}

# ---------------------------------------------------------------------------
# Step 1 — Check if MOH files already exist
# ---------------------------------------------------------------------------

check_existing_moh() {
    log_info "Checking for existing MOH audio files in ${MOH_DIR} ..."

    if [[ ! -d "$MOH_DIR" ]]; then
        log_warn "MOH directory does not exist: ${MOH_DIR}"
        return 1
    fi

    # Look for .wav, .ulaw, .alaw, .gsm, .sln, or .sln16 files
    local count
    count=$(find "$MOH_DIR" -maxdepth 1 -type f \( \
        -name '*.wav' -o -name '*.ulaw' -o -name '*.alaw' \
        -o -name '*.gsm' -o -name '*.sln' -o -name '*.sln16' \
    \) 2>/dev/null | wc -l)

    if [[ "$count" -gt 0 ]]; then
        log_ok "Found ${count} audio file(s) in ${MOH_DIR}. MOH is already installed."
        return 0
    else
        log_warn "No audio files found in ${MOH_DIR}."
        return 1
    fi
}

# ---------------------------------------------------------------------------
# Step 2 — Option A: Install via apt-get (Debian/Ubuntu)
# ---------------------------------------------------------------------------

install_via_apt() {
    log_info "Attempting Option A: apt-get install asterisk-moh-opsound-wav ..."

    if ! command -v apt-get &>/dev/null; then
        log_warn "apt-get not found — skipping Option A."
        return 1
    fi

    apt-get update -qq 2>/dev/null || true

    if apt-get install -y asterisk-moh-opsound-wav 2>/dev/null; then
        log_ok "Package asterisk-moh-opsound-wav installed successfully."
        return 0
    else
        log_warn "apt-get install failed — will try Option B."
        return 1
    fi
}

# ---------------------------------------------------------------------------
# Step 3 — Option B: Download from Asterisk sounds repository
# ---------------------------------------------------------------------------

install_via_download() {
    log_info "Attempting Option B: downloading MOH files from Asterisk sounds repository ..."

    # Ensure we have a download tool
    local downloader=""
    if command -v wget &>/dev/null; then
        downloader="wget"
    elif command -v curl &>/dev/null; then
        downloader="curl"
    else
        log_error "Neither wget nor curl is available. Cannot download MOH files."
        return 1
    fi

    # Create MOH directory if it doesn't exist
    mkdir -p "$MOH_DIR"

    local tmp_file
    tmp_file=$(mktemp /tmp/asterisk-moh-XXXXXX.tar.gz)

    local download_url="${ASTERISK_SOUNDS_URL}/${SOUNDS_PACKAGE}"
    log_info "Downloading ${download_url} ..."

    if [[ "$downloader" == "wget" ]]; then
        if ! wget -q -O "$tmp_file" "$download_url"; then
            log_warn "Download failed for ${SOUNDS_PACKAGE}. Trying older version ..."
            download_url="${ASTERISK_SOUNDS_URL}/asterisk-moh-opsound-wav-2.03.tar.gz"
            if ! wget -q -O "$tmp_file" "$download_url"; then
                log_error "Download failed. Check network connectivity."
                rm -f "$tmp_file"
                return 1
            fi
        fi
    else
        if ! curl -sL -o "$tmp_file" "$download_url"; then
            log_warn "Download failed for ${SOUNDS_PACKAGE}. Trying older version ..."
            download_url="${ASTERISK_SOUNDS_URL}/asterisk-moh-opsound-wav-2.03.tar.gz"
            if ! curl -sL -o "$tmp_file" "$download_url"; then
                log_error "Download failed. Check network connectivity."
                rm -f "$tmp_file"
                return 1
            fi
        fi
    fi

    log_info "Extracting to ${MOH_DIR} ..."
    tar -xzf "$tmp_file" -C "$MOH_DIR" --strip-components=0 2>/dev/null || \
    tar -xzf "$tmp_file" -C "$MOH_DIR" 2>/dev/null

    rm -f "$tmp_file"

    # Set ownership so Asterisk can read the files
    chown -R asterisk:asterisk "$MOH_DIR" 2>/dev/null || true

    log_ok "MOH files extracted to ${MOH_DIR}."
    return 0
}

# ---------------------------------------------------------------------------
# Step 4 — Verify installation
# ---------------------------------------------------------------------------

verify_installation() {
    log_info "Verifying MOH installation ..."

    if [[ ! -d "$MOH_DIR" ]]; then
        log_error "MOH directory still does not exist: ${MOH_DIR}"
        return 1
    fi

    local count
    count=$(find "$MOH_DIR" -maxdepth 1 -type f \( \
        -name '*.wav' -o -name '*.ulaw' -o -name '*.alaw' \
        -o -name '*.gsm' -o -name '*.sln' -o -name '*.sln16' \
    \) 2>/dev/null | wc -l)

    if [[ "$count" -eq 0 ]]; then
        log_error "No audio files found in ${MOH_DIR} after installation."
        return 1
    fi

    log_ok "Verified: ${count} audio file(s) present in ${MOH_DIR}."

    # List the first few files for confirmation
    log_info "Sample files:"
    find "$MOH_DIR" -maxdepth 1 -type f \( \
        -name '*.wav' -o -name '*.ulaw' -o -name '*.alaw' \
        -o -name '*.gsm' -o -name '*.sln' -o -name '*.sln16' \
    \) 2>/dev/null | head -5 | while read -r f; do
        echo "        $(basename "$f")"
    done

    return 0
}

# ---------------------------------------------------------------------------
# Step 5 — Check / create musiconhold.conf
# ---------------------------------------------------------------------------

ensure_moh_conf() {
    log_info "Checking musiconhold.conf at ${MOH_CONF} ..."

    if [[ ! -f "$MOH_CONF" ]]; then
        log_warn "musiconhold.conf not found — creating default configuration."
        cat > "$MOH_CONF" <<'EOF'
; =============================================================================
; musiconhold.conf — Music on Hold configuration
; =============================================================================
; Auto-generated by install_moh.sh
;

[default]
mode=files
directory=/var/lib/asterisk/moh
EOF
        chown asterisk:asterisk "$MOH_CONF" 2>/dev/null || true
        log_ok "Created ${MOH_CONF} with [default] class."
        return 0
    fi

    # File exists — check for [default] section with correct settings
    if grep -q '^\[default\]' "$MOH_CONF"; then
        log_ok "[default] class found in musiconhold.conf."

        # Verify mode=files
        if grep -q 'mode=files' "$MOH_CONF"; then
            log_ok "  mode=files is configured."
        else
            log_warn "  mode=files NOT found. You may need to add 'mode=files' under [default]."
        fi

        # Verify directory
        if grep -q "directory=${MOH_DIR}" "$MOH_CONF" || grep -q "directory=/var/lib/asterisk/moh" "$MOH_CONF"; then
            log_ok "  directory=${MOH_DIR} is configured."
        else
            log_warn "  directory=${MOH_DIR} NOT found. You may need to set 'directory=/var/lib/asterisk/moh' under [default]."
        fi
    else
        log_warn "[default] class not found in musiconhold.conf."
        log_info "Appending [default] class to ${MOH_CONF} ..."
        cat >> "$MOH_CONF" <<'EOF'

; Added by install_moh.sh
[default]
mode=files
directory=/var/lib/asterisk/moh
EOF
        log_ok "Appended [default] class to ${MOH_CONF}."
    fi

    return 0
}

# ---------------------------------------------------------------------------
# Step 6 — Reload Asterisk MOH module (if Asterisk is running)
# ---------------------------------------------------------------------------

reload_moh() {
    if command -v asterisk &>/dev/null && asterisk -rx "core show version" &>/dev/null; then
        log_info "Reloading Asterisk MOH module ..."
        asterisk -rx "moh reload" 2>/dev/null || true
        log_ok "MOH module reloaded."
    else
        log_info "Asterisk is not running or not accessible — skipping MOH reload."
        log_info "Run 'asterisk -rx \"moh reload\"' after starting Asterisk."
    fi
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

main() {
    echo "============================================================"
    echo "  Asterisk Music on Hold (MOH) Installer"
    echo "============================================================"
    echo ""

    check_root

    # Step 1: Check if already installed
    if check_existing_moh; then
        ensure_moh_conf
        echo ""
        log_ok "MOH is already set up. No action needed."
        exit 0
    fi

    # Step 2: Try Option A (apt-get)
    local installed=false
    if install_via_apt; then
        installed=true
    fi

    # Step 3: Try Option B (download) if Option A failed
    if [[ "$installed" == "false" ]]; then
        if install_via_download; then
            installed=true
        fi
    fi

    # Step 4: Verify
    if [[ "$installed" == "false" ]]; then
        log_error "Failed to install MOH files via both methods."
        log_error "Please manually place .wav files in ${MOH_DIR}."
        exit 1
    fi

    if ! verify_installation; then
        log_error "Installation verification failed."
        exit 1
    fi

    # Step 5: Ensure musiconhold.conf is correct
    ensure_moh_conf

    # Step 6: Reload MOH if Asterisk is running
    reload_moh

    echo ""
    echo "============================================================"
    log_ok "MOH installation complete!"
    echo "============================================================"
}

main "$@"
