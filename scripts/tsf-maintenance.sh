#!/bin/sh
# Installed cron jobs run only while playback services and their storage are ready.
set -a
. /etc/tesla-sentry.conf || exit 1
set +a
if [ -n "${TSF_CARD_UUID:-}" ]; then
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
        if [ "$tsf_pending_resize" = "0" ] && [ -x /etc/init.d/tesla-live ] && ! /etc/init.d/tesla-live running >/dev/null 2>&1; then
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
