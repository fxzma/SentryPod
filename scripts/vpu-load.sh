#!/bin/sh
# Idempotent runtime loader for Unisoc T760 (F50) hardware VPU kernel modules
# and Android Bionic chroot runtime artifacts.
# Exits 0 when hardware VPU is ready; exits non-zero safely on unsupported platforms.
set -u

TSF_DIR="${TSF_DIR:-/opt/tesla-sentry}"
VPU_SRC="${TSF_VPU_DIR:-$TSF_DIR/vpu}"
ANDROID_ROOT="${TSF_ANDROID_ROOT:-/opt/mu300/android}"
CHROOT_VPU_REL="${TSF_VPU_CHROOT_REL:-/opt/sentrypod-vpu}"
CHROOT_VPU="$ANDROID_ROOT$CHROOT_VPU_REL"
EXPECTED_KVER="${TSF_VPU_EXPECTED_KVER:-5.4.254-gb50db5b6224c}"

KVER=$(uname -r 2>/dev/null || echo "")
if [ "$KVER" != "$EXPECTED_KVER" ]; then
    echo "[vpu-load] unsupported kernel: $KVER (expected $EXPECTED_KVER)" >&2
    exit 1
fi

if [ ! -e "$ANDROID_ROOT/system/bin/linker64" ] && [ ! -L "$ANDROID_ROOT/system/bin/linker64" ]; then
    echo "[vpu-load] missing Android linker: $ANDROID_ROOT/system/bin/linker64" >&2
    exit 1
fi

mod_loaded() {
    awk -v m="$1" '$1 == m { found=1 } END { exit !found }' /proc/modules 2>/dev/null
}

load_ko() {
    mname="$1"
    mpath="$2"
    mod_loaded "$mname" && return 0
    [ -f "$mpath" ] || { echo "[vpu-load] missing module: $mpath" >&2; return 1; }
    insmod "$mpath" || { echo "[vpu-load] insmod failed: $mpath" >&2; return 1; }
}

# 1. Load stock prerequisite modules from /lib/modules/<kver>
STOCK_MODS="/lib/modules/$KVER"
load_ko unisoc_iommu "$STOCK_MODS/unisoc-iommu.ko" || exit 1
load_ko apsys_dvfs "$STOCK_MODS/apsys-dvfs.ko" || exit 1

# 2. Load bundled VPU runtime modules
load_ko sprd_ion "$VPU_SRC/ko/sprd-ion.ko" || exit 1
load_ko sprd_vpu_pw_domain "$VPU_SRC/ko/sprd-vpu-pw-domain.ko" || exit 1
load_ko vpu "$VPU_SRC/ko/vpu.ko" || exit 1

# 3. Ensure VPU device nodes are visible inside Android chroot /dev
for name in ion sprd_vsp vpu_enc0 vpu_enc1; do
    host_dev="/dev/$name"
    ch_dev="$ANDROID_ROOT/dev/$name"
    [ -c "$host_dev" ] || continue
    if [ ! -c "$ch_dev" ]; then
        mm=$(ls -l "$host_dev" 2>/dev/null | awk '{gsub(/,/, "", $5); print $5, $6}')
        maj=$(echo "$mm" | awk '{print $1}')
        min=$(echo "$mm" | awk '{print $2}')
        if [ -n "$maj" ] && [ -n "$min" ]; then
            mknod "$ch_dev" c "$maj" "$min" 2>/dev/null || true
            chmod 0660 "$ch_dev" 2>/dev/null || true
        fi
    fi
done

# 4. Sync compiled VPU CLIs and vendor OMX shared libraries into Android chroot
if [ -d "$VPU_SRC/bin" ] && [ -d "$VPU_SRC/lib" ]; then
    mkdir -p "$CHROOT_VPU"
    for f in "$VPU_SRC"/bin/* "$VPU_SRC"/lib/*; do
        [ -f "$f" ] || continue
        b=$(basename "$f")
        dst="$CHROOT_VPU/$b"
        if [ ! -f "$dst" ] || ! cmp -s "$f" "$dst" 2>/dev/null; then
            cp -f "$f" "$dst.tmp" && mv -f "$dst.tmp" "$dst"
        fi
    done
    chmod 0755 "$CHROOT_VPU"/vpu_h26* 2>/dev/null || true
    chmod 0644 "$CHROOT_VPU"/*.so 2>/dev/null || true
fi

# 5. Final readiness check
for dev in /dev/sprd_vsp /dev/vpu_enc0 /dev/ion; do
    [ -c "$dev" ] || { echo "[vpu-load] missing device node: $dev" >&2; exit 1; }
    [ -c "$ANDROID_ROOT$dev" ] || { echo "[vpu-load] missing chroot device node: $ANDROID_ROOT$dev" >&2; exit 1; }
done
for bin in vpu_h264_dec vpu_h265_dec vpu_h264_enc vpu_h265_enc; do
    [ -x "$CHROOT_VPU/$bin" ] || { echo "[vpu-load] missing binary: $CHROOT_VPU/$bin" >&2; exit 1; }
done
for lib in libmemion.so libomx_avcdec_hw_sprd.so libomx_avcenc_hw_sprd.so libomx_hevcdec_hw_sprd.so libomx_hevcenc_hw_sprd.so; do
    [ -f "$CHROOT_VPU/$lib" ] || { echo "[vpu-load] missing library: $CHROOT_VPU/$lib" >&2; exit 1; }
done

exit 0
