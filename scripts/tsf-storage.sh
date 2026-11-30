#!/bin/sh
# Shared by the fresh-install boot and maintenance entry points.
tsf_storage_ready() {
    [ -n "${TSF_CARD_UUID:-}" ] && [ -n "${TSF_CARD_MNT:-}" ] || return 1
    tsf_dev=$(blkid -U "$TSF_CARD_UUID" 2>/dev/null) || return 1
    [ -b "$tsf_dev" ] || return 1
    tsf_source=$(awk -v m="$TSF_CARD_MNT" '$2 == m && $3 == "ext4" && $4 ~ /(^|,)rw(,|$)/ {print $1}' /proc/mounts)
    [ -n "$tsf_source" ] || return 1
    [ "$(readlink -f "$tsf_source")" = "$(readlink -f "$tsf_dev")" ]
}

tsf_needs_card() {
    [ "${TSF_STORAGE_MODE:-}" = "internal" ] && return 1
    [ -n "${TSF_CARD_UUID:-}" ] || [ "${TSF_STORAGE_MODE:-card}" = "card" ] || [ "${TSF_STORAGE_MODE:-}" = "hybrid" ]
}

tsf_img_storage_ready() {
    if [ "${TSF_STORAGE_MODE:-}" = "internal" ] || [ "${TSF_IMG_POOL:-}" = "internal" ]; then
        [ -f "${TSF_IMG:-/opt/tesla-sentry/data/teslacam.img}" ]
        return $?
    fi
    tsf_storage_ready
}

tsf_archive_storage_ready() {
    if [ "${TSF_STORAGE_MODE:-}" = "internal" ] || [ "${TSF_ARCHIVE_POOL:-}" = "internal" ]; then
        [ -d "${TSF_ARCHIVE:-/opt/tesla-sentry/data/archive}" ]
        return $?
    fi
    tsf_storage_ready
}

tsf_live_storage_ready() {
    tsf_img_storage_ready && tsf_archive_storage_ready
}
