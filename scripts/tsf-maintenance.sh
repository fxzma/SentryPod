#!/bin/sh
# Installed cron jobs run only while playback services and their storage are ready.
set -a
. /etc/tesla-sentry.conf || exit 1
set +a
if [ "${TSF_STORAGE_MODE:-}" = "internal" ] || [ "${TSF_STORAGE_MODE:-}" = "hybrid" ]; then
    . "$TSF_DIR/tsf-storage.sh" || exit 1
    case "$1" in
        usb) tsf_img_storage_ready || exit 1 ;;
        audio) tsf_live_storage_ready || exit 1 ;;
    esac
elif [ -n "${TSF_CARD_UUID:-}" ]; then
    . "$TSF_DIR/tsf-storage.sh" || exit 1
    tsf_storage_ready || exit 1
else
    [ -f "${TSF_IMG:-/opt/tesla-sentry/teslacam.img}" ] || exit 1
fi
/etc/init.d/tesla-viewer running >/dev/null 2>&1 || exit 0
case "$1" in
    usb)
        # 若数据盘与查看器均正常且无调容恢复残留，但同步服务 tesla-live 意外停止，自动拉起
        tsf_pending_resize=0
        for tsf_p in "$TSF_IMG.resize-state" "$TSF_IMG.resize-new" "$TSF_IMG.resize-backup"; do
            [ ! -e "$tsf_p" ] || tsf_pending_resize=1
        done
        tsf_can_live=1
        if [ "${TSF_STORAGE_MODE:-}" = "hybrid" ]; then
            tsf_live_storage_ready || tsf_can_live=0
        fi
        if [ "$tsf_pending_resize" = "0" ] && [ "$tsf_can_live" = "1" ] && [ -x /etc/init.d/tesla-live ] && ! /etc/init.d/tesla-live running >/dev/null 2>&1; then
            /etc/init.d/tesla-live start >/dev/null 2>&1 || true
        fi
        exec /bin/sh "$TSF_DIR/usb-selfheal.sh"
        ;;
    audio)
        for tsf_audio in "$TSF_ARCHIVE"/boombox-queue/*.wav "$TSF_ARCHIVE"/boombox-queue/*.mp3; do
            [ -f "$tsf_audio" ] && exec /bin/sh "$TSF_DIR/tesla-sync.sh"
        done
        exit 0
        ;;
    *) exit 2 ;;
esac
