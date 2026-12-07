"""Unit tests for TF card guardrails, Web setup wizard API/security, and .run installer builder."""
import hashlib
import http.client
import importlib.util
import io
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
GIB = 1 << 30


def load_mod(rel, name):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PrepareCardGuardrailsTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_mod('scripts/prepare-card.py', 'prepare_card_test')
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / 'proc').mkdir(parents=True)
        (self.root / 'sys/block').mkdir(parents=True)
        (self.root / 'mnt/mmc').mkdir(parents=True)

    def _add_disk(self, name, gib, dev_type='SD', removable=1, ro=0, model='SD128', parts=()):
        d = self.root / 'sys/block' / name
        (d / 'device').mkdir(parents=True, exist_ok=True)
        (d / 'size').write_text(str(gib * GIB // 512) + '\n', encoding='utf-8')
        (d / 'device/type').write_text(dev_type + '\n', encoding='utf-8')
        (d / 'device/name').write_text(model + '\n', encoding='utf-8')
        (d / 'removable').write_text(str(removable) + '\n', encoding='utf-8')
        (d / 'ro').write_text(str(ro) + '\n', encoding='utf-8')
        for idx, p_gib in enumerate(parts, 1):
            pname = f'{name}p{idx}' if name[-1].isdigit() else f'{name}{idx}'
            pd = d / pname
            pd.mkdir(parents=True, exist_ok=True)
            (pd / 'partition').write_text(str(idx) + '\n', encoding='utf-8')
            (pd / 'size').write_text(str(p_gib * GIB // 512) + '\n', encoding='utf-8')

    def test_internal_emmc_os_disk_and_installer_source_disk_are_strictly_protected(self):
        self._add_disk('mmcblk0', 64, dev_type='MMC', removable=0, model='F50-eMMC', parts=(8, 48))
        self._add_disk('mmcblk1', 128, dev_type='SD', removable=1, model='SC128', parts=(128,))
        self._add_disk('mmcblk2', 128, dev_type='SD', removable=1, model='SELF-SRC', parts=(128,))
        self._add_disk('mmcblk3', 8, dev_type='SD', removable=1, model='TINY8G')
        self._add_disk('mmcblk4', 64, dev_type='SD', removable=1, ro=1, model='RO-CARD')
        (self.root / 'proc/mounts').write_text(
            '/dev/mmcblk0p1 / ext4 rw 0 0\n'
            '/dev/mmcblk2p1 /mnt/src ext4 rw 0 0\n',
            encoding='utf-8',
        )

        def fake_blkid(cmd):
            dev = cmd[-1]
            tag = cmd[cmd.index('-s') + 1]
            table = {
                ('/dev/mmcblk1p1', 'TYPE'): 'exfat',
                ('/dev/mmcblk1p1', 'UUID'): 'EXFAT-1',
                ('/dev/mmcblk2p1', 'TYPE'): 'ext4',
            }
            return types.SimpleNamespace(returncode=0, stdout=table.get((dev, tag), ''))

        cards = {c['name']: c for c in self.mod.discover_cards(
            root=self.root, source_path='/mnt/src/f50-device-source', blkid_runner=fake_blkid)}

        self.assertFalse(cards['mmcblk0']['safe_to_format'])
        self.assertEqual(cards['mmcblk0']['status'], 'protected')
        self.assertEqual(cards['mmcblk0']['partitions'], [])
        self.assertEqual(cards['mmcblk0']['partition_count'], 2)
        self.assertFalse(cards['mmcblk2']['safe_to_format'])
        self.assertIn('当前安装程序', cards['mmcblk2']['block_reason'])
        self.assertFalse(cards['mmcblk3']['safe_to_format'])
        self.assertFalse(cards['mmcblk4']['safe_to_format'])

        self.assertTrue(cards['mmcblk1']['safe_to_format'])
        self.assertEqual(cards['mmcblk1']['status'], 'needs_format')
        self.assertEqual(cards['mmcblk1']['primary_fstype'], 'exfat')

        # Formatting a protected disk MUST fail even with exact confirmation token
        with self.assertRaisesRegex(self.mod.CardError, '安全护栏拒绝'):
            self.mod.format_card_ext4('mmcblk0', 'mmcblk0', root=self.root, runner=lambda *a, **k: '')
        with self.assertRaisesRegex(self.mod.CardError, '安全护栏拒绝'):
            self.mod.format_card_ext4('mmcblk2', 'mmcblk2', root=self.root,
                                      source_path='/mnt/src/f50-device-source', runner=lambda *a, **k: '')
        # Formatting external disk with wrong confirm token MUST fail
        with self.assertRaisesRegex(self.mod.CardError, '二次确认不匹配'):
            self.mod.format_card_ext4('mmcblk1', 'YES', root=self.root, runner=lambda *a, **k: '')

    def test_format_external_card_invokes_partition_mkfs_and_mount(self):
        self._add_disk('mmcblk1', 128, dev_type='SD', removable=1, parts=(128,))
        (self.root / 'proc/mounts').write_text('/dev/mmcblk1p1 /mnt/auto exfat rw 0 0\n', encoding='utf-8')
        calls = []

        def fake_runner(cmd, **kw):
            calls.append(cmd)
            return ''

        def fake_blkid(cmd):
            tag = cmd[cmd.index('-s') + 1]
            return types.SimpleNamespace(returncode=0, stdout={'TYPE': 'ext4', 'UUID': 'new-uuid-42', 'LABEL': 'TSF_DATA'}.get(tag, ''))

        with patch.object(self.mod.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=120 * GIB, used=1 * GIB, free=119 * GIB)):
            res = self.mod.format_card_ext4(
                'mmcblk1', 'mmcblk1', data_mount='/mnt/mmc', root=self.root,
                runner=fake_runner, blkid_runner=fake_blkid)

        self.assertEqual(res['device'], '/dev/mmcblk1p1')
        self.assertEqual(res['uuid'], 'new-uuid-42')
        self.assertTrue(res['allocation']['compatible'])
        joined = [' '.join(c) for c in calls]
        self.assertTrue(any('umount' in s and '/mnt/auto' in s for s in joined))
        self.assertTrue(any('sfdisk' in s and '/dev/mmcblk1' in s for s in joined))
        self.assertTrue(any(('mkfs.ext4' in s or 'mke2fs' in s) and '-m 1' in s and '/dev/mmcblk1p1' in s for s in joined))
        self.assertTrue(any('mount' in s and '/dev/mmcblk1p1' in s and '/mnt/mmc' in s for s in joined))

    def test_pure_python_mbr_builder_is_valid(self):
        total_sectors = (128 * GIB) // 512
        mbr = self.mod.build_single_mbr(total_sectors)
        self.assertEqual(len(mbr), 512)
        self.assertEqual(mbr[510:512], b'\x55\xaa')
        status, _, ptype, _, lba_start, lba_count = struct.unpack('<B3sB3sII', mbr[446:462])
        self.assertEqual(status, 0x00)
        self.assertEqual(ptype, 0x83)
        self.assertEqual(lba_start, 2048)
        self.assertEqual(lba_count, total_sectors - 2048)

        # _write_mbr_python wipes stale superfloppy ext4 superblock at offset 1024
        fake_disk = self.root / 'fake_mmcblk1.img'
        raw = bytearray(8192)
        raw[1024 + 56:1024 + 58] = b'\x53\xef'  # ext4 magic at 0x438
        fake_disk.write_bytes(raw)
        self.mod._write_mbr_python(str(fake_disk), total_sectors)
        after = fake_disk.read_bytes()
        self.assertEqual(after[510:512], b'\x55\xaa')
        self.assertEqual(after[512:4096], bytes(3584))

    def test_format_already_mounted_whole_disk_ext4_unmounts_before_repartition(self):
        self._add_disk('mmcblk1', 64, dev_type='SD', removable=0, model='SD')
        (self.root / 'proc/mounts').write_text('/dev/mmcblk1 /mnt/mmc ext4 rw,noatime 0 0\n', encoding='utf-8')
        calls = []

        def fake_blkid(cmd):
            tag = cmd[cmd.index('-s') + 1]
            return types.SimpleNamespace(returncode=0, stdout={'TYPE': 'ext4', 'UUID': 'new-u1', 'LABEL': 'TSF_DATA'}.get(tag, ''))

        with patch.object(self.mod.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=58 * GIB, used=0, free=57 * GIB)):
            res = self.mod.format_card_ext4(
                'mmcblk1', 'mmcblk1', data_mount='/mnt/mmc', root=self.root,
                runner=lambda cmd, **kw: calls.append(cmd) or '', blkid_runner=fake_blkid,
            )
        self.assertEqual(res['device'], '/dev/mmcblk1p1')
        self.assertTrue(any('umount' in ' '.join(c) and '/mnt/mmc' in ' '.join(c) for c in calls))

    def test_mke2fs_progress_parser_handles_real_pty_output_and_nodiscard(self):
        # 1) Exact mke2fs 1.47.3 PTY capture (with discard + \x08 backspaces), fed in tiny 7-char chunks
        raw_discard = (
            'mke2fs 1.47.3 (8-Jul-2025)\r\n'
            'Discarding device blocks:     0/65536\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08'
            ' 32768/65536\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08'
            '            \x08\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08\x08done\r\n'
            'Allocating group tables: 0/8\x08\x08\x08   \x08\x08\x08done\r\n'
            'Writing inode tables: 0/8\x08\x08\x084/8\x08\x08\x08   \x08\x08\x08done\r\n'
            'Creating journal (4096 blocks): done\r\n'
            'Writing superblocks and filesystem accounting information: 0/8\x08\x08\x08   \x08\x08\x08done\r\n'
        )
        p1 = self.mod.Mke2fsProgressParser()
        evs = []
        for i in range(0, len(raw_discard), 7):
            evs.extend(p1.feed(raw_discard[i:i + 7]))
        self.assertTrue(p1.saw_discard)
        pcts = [e['percent'] for e in evs]
        self.assertEqual(pcts, sorted(pcts), 'progress must be strictly monotonic')
        self.assertTrue(any(e['phase'] == 'discard' and '32,768 / 65,536' in e['detail'] for e in evs))
        self.assertTrue(any(e['phase'] == 'inode' and '4 / 8' in e['detail'] for e in evs))
        self.assertEqual(p1.percent, 95)

        # 2) -E nodiscard capture: skips discard cleanly, maps alloc..superblock across 10..95%
        raw_nodiscard = (
            'mke2fs 1.47.3 (8-Jul-2025)\r\n'
            'Allocating group tables: 0/472\x08\x08\x08\x08\x08done\r\n'
            'Writing inode tables: 236/472\x08\x08\x08\x08\x08\x08\x08done\r\n'
            'Creating journal (262144 blocks): done\r\n'
            'Writing superblocks and filesystem accounting information: 472/472\x08\x08\x08\x08\x08\x08\x08done\r\n'
        )
        p2 = self.mod.Mke2fsProgressParser()
        evs2 = p2.feed(raw_nodiscard)
        self.assertFalse(p2.saw_discard)
        self.assertTrue(any(e['phase'] == 'inode' and '236 / 472' in e['detail'] for e in evs2))
        self.assertEqual(p2.percent, 95)

    def test_recommend_allocation_valid_across_card_sizes(self):
        for gib in (24, 58, 116, 232, 465):
            rec = self.mod.recommend_allocation(gib * GIB, gib * GIB)
            self.assertTrue(rec['compatible'], f'expected compatible for {gib} GiB')
            for name, p in rec['presets'].items():
                self.assertLessEqual(p['required_gb'], gib, f'{name} exceeded {gib} GiB')
                self.assertLessEqual(p['drive_gb'], p['archive_gb'])
                self.assertTrue(1 <= p['size_gb'] <= 2047)
        tiny = self.mod.recommend_allocation(12 * GIB, 12 * GIB)
        self.assertFalse(tiny['compatible'])

    def test_nonstandard_ext4_mountpoint_is_reported_and_loop_device_rejected(self):
        self._add_disk('mmcblk1', 128, dev_type='SD', removable=1, model='SC128', parts=(128,))
        (self.root / 'proc/mounts').write_text('/dev/mmcblk1p1 /mnt/mu300-disk ext4 rw,noatime 0 0\n', encoding='utf-8')

        def fake_blkid(cmd):
            tag = cmd[cmd.index('-s') + 1]
            return types.SimpleNamespace(returncode=0, stdout={'TYPE': 'ext4', 'UUID': 'card-uuid-99'}.get(tag, ''))

        cards = self.mod.discover_cards(root=self.root, data_mount='/mnt/mmc', blkid_runner=fake_blkid)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]['status'], 'mountable_ext4')
        self.assertEqual(cards[0]['other_mountpoints'], ['/mnt/mu300-disk'])

        with self.assertRaisesRegex(self.mod.CardError, '循环镜像'):
            self.mod.mount_existing_ext4('/dev/loop0', data_mount='/mnt/mmc', root=self.root, runner=lambda *a, **k: '')

    def test_discover_internal_storage_distinguishes_standard_64g_and_storage_256g_edition(self):
        (self.root / 'proc/mounts').write_text('/dev/loop0 / ext4 rw,noatime 0 0\n', encoding='utf-8')
        # Standard 64G F50 (~31.6 GiB rootfs): strictly ineligible for internal / hybrid modes
        std = self.mod.discover_internal_storage(
            root=self.root,
            disk_usage_fn=lambda _p: types.SimpleNamespace(total=int(31.6 * GIB), used=int(3.6 * GIB), free=28 * GIB),
        )
        self.assertEqual(std['edition'], 'standard')
        self.assertFalse(std['is_storage_edition'])
        self.assertFalse(std['eligible'])
        self.assertIsNone(std['allocation'])
        self.assertEqual(std['os_reserve_gib'], 8)
        self.assertIn('普通版', std['reason'])

        # Storage 256G F50 (~207 GiB rootfs, 200 GiB free): eligible with 8 GiB OS reserve deducted -> 192 GiB
        sto = self.mod.discover_internal_storage(
            root=self.root,
            disk_usage_fn=lambda _p: types.SimpleNamespace(total=207 * GIB, used=7 * GIB, free=200 * GIB),
        )
        self.assertEqual(sto['edition'], 'storage')
        self.assertTrue(sto['is_storage_edition'])
        self.assertTrue(sto['eligible'])
        self.assertEqual(sto['os_reserve_gib'], 8)
        self.assertEqual(sto['allocatable_gib'], 192)
        self.assertTrue(sto['allocation']['compatible'])
        self.assertEqual(sto['allocation']['usable_gib'], 192)
        self.assertEqual(sto['allocation']['os_reserve_gib'], 8)

        # Hybrid allocation: USB+cache on internal (192 GiB), archive on 119 GiB TF card (0 OS reserve)
        hyb = self.mod.recommend_hybrid_allocation(
            192 * GIB, 119 * GIB, {'img': 'internal', 'archive': 'card', 'cache': 'internal'},
            internal_total_bytes=207 * GIB, card_total_bytes=120 * GIB,
        )
        self.assertTrue(hyb['compatible'])
        self.assertTrue(hyb['split_img_archive'])
        self.assertEqual(hyb['pools']['internal']['os_reserve_gib'], 8)
        self.assertEqual(hyb['pools']['card']['os_reserve_gib'], 0)
        self.assertEqual(hyb['max_usb_gb'], 192)
        self.assertEqual(hyb['max_archive_gb'], 119)  # full 119 GiB TF card allocatable, NO forced reserve!

        # Hybrid allocation: USB+archive on TF card, cache offloaded to internal
        hyb_cache = self.mod.recommend_hybrid_allocation(
            192 * GIB, 119 * GIB, {'img': 'card', 'archive': 'card', 'cache': 'internal'},
            internal_total_bytes=207 * GIB, card_total_bytes=120 * GIB,
        )
        self.assertTrue(hyb_cache['compatible'])
        self.assertFalse(hyb_cache['split_img_archive'])
        self.assertEqual(hyb_cache['pools']['card']['cache_gb'], 0)
        self.assertEqual(hyb_cache['pools']['internal']['cache_gb'], 0)


class InstallerPasswordFileTest(unittest.TestCase):
    def test_password_file_validation_and_write(self):
        mod = load_mod('scripts/install-f50.py', 'install_f50_pw')
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pw_file = root / 'pw.txt'
        pw_file.write_text('MyStrongPass!99\n', encoding='utf-8')
        args = mod.arguments(['--size-gb', '1', '--archive-gb', '2', '--drive-gb', '1', '--password-file', str(pw_file)])
        inst = mod.Installer(REPO, args, root=root)
        # password_file must never leak into installation.json options_record
        self.assertNotIn('password_file', inst.options_record())


class SetupWizardWebApiTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_mod('scripts/setup-wizard.py', 'setup_wizard_test')
        self.state = self.mod.WizardState(
            source_dir=REPO, data_mount='/mnt/mmc', target_port=8080, wizard_port=0,
            demo=True,
        )
        self.server = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(self.state))
        self.port = self.server.server_address[1]
        self.state.wizard_port = self.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _req(self, method, path, body=None, extra_headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = dict(extra_headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_direct_access_same_origin_guard_and_end_to_end_demo_flow(self):
        status, html_bytes = self._req('GET', '/')
        self.assertEqual(status, 200)
        html = html_bytes.decode('utf-8')
        self.assertIn('SentryPod 安装向导', html)
        self.assertNotIn('pin-input', html)

        # Direct access without PIN works immediately; cross-origin browser POSTs are blocked
        status, raw = self._req('GET', '/api/setup/ping')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['unlocked'])

        status, _ = self._req(
            'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'},
            extra_headers={'Origin': 'https://evil.example'},
        )
        self.assertEqual(status, 403)
        status, _ = self._req(
            'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'},
            extra_headers={'Sec-Fetch-Site': 'cross-site'},
        )
        self.assertEqual(status, 403)

        # Step 1 & 2: env + cards
        status, raw = self._req('GET', '/api/setup/env')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['can_proceed'])

        status, raw = self._req('GET', '/api/setup/cards')
        cards = json.loads(raw)
        self.assertEqual([c['name'] for c in cards['external_cards']], ['mmcblk1'])
        self.assertEqual([c['name'] for c in cards['protected_disks']], ['mmcblk0'])
        self.assertIsNone(cards['mounted'])

        # Format guardrail check: protected disk & wrong confirm must fail
        status, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk0', 'confirm': 'mmcblk0'})
        self.assertEqual(status, 400)
        status, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'wrong'})
        self.assertEqual(status, 400)

        # Format mmcblk1 succeeds and mounts (same-origin browser Origin allowed)
        status, raw = self._req(
            'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'},
            extra_headers={'Origin': f'http://127.0.0.1:{self.port}', 'Sec-Fetch-Site': 'same-origin'},
        )
        self.assertEqual(status, 200)
        self.assertIsNotNone(json.loads(raw)['mounted'])

        # Step 3: quota validation
        status, raw = self._req('POST', '/api/setup/validate-quota', {'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['ok'])

        # Step 4 & 5: blank password defaults to 'admin' (no random 24-char password); short custom password rejected
        status_bad, _ = self._req('POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12,
            'port': 8080, 'auto_password': False, 'password': '123', 'install_font': True,
        })
        self.assertEqual(status_bad, 400)

        status, _ = self._req('POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12,
            'port': 8080, 'auto_password': False, 'password': '', 'install_font': True,
        })
        self.assertEqual(status, 202)
        deadline = time.monotonic() + 8
        snap = {}
        while time.monotonic() < deadline:
            _, raw = self._req('GET', '/api/setup/progress')
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertTrue(snap['completed'])
        self.assertIn('admin', snap['result']['password_display'])
        self.assertFalse(snap['result']['password_generated'])

        # After completion, mutating endpoints must be locked with 410 Gone
        status, _ = self._req('POST', '/api/setup/install', {'mode': 'apply'})
        self.assertEqual(status, 410)

    def test_detect_lan_ips_prefers_lan_over_cellular_wan(self):
        fake_ip_out = (
            '1: lo    inet 127.0.0.1/8 scope host lo\n'
            '4: sipa_eth0    inet 10.8.247.95/8 scope global sipa_eth0\n'
            '7: br-lan    inet 192.168.77.1/24 brd 192.168.77.255 scope global br-lan\n'
        )
        with patch.object(self.mod.subprocess, 'check_output', return_value=fake_ip_out):
            self.assertEqual(self.mod.detect_lan_ips(), ['192.168.77.1'])

    def test_standard_edition_blocks_internal_and_hybrid_while_storage_edition_supports_both(self):
        # 1) Default demo is 64G Standard Edition: internal & hybrid MUST be rejected
        status, raw = self._req('GET', '/api/setup/cards')
        self.assertEqual(status, 200)
        cards = json.loads(raw)
        self.assertFalse(cards['internal_storage']['eligible'])
        self.assertEqual(cards['supported_modes'], ['card'])

        status, raw = self._req('POST', '/api/setup/storage-plan', {'storage_mode': 'internal'})
        self.assertEqual(status, 400)
        self.assertIn('普通版', raw.decode('utf-8'))
        status, raw = self._req('POST', '/api/setup/storage-plan', {
            'storage_mode': 'hybrid', 'roles': {'img': 'internal', 'archive': 'card', 'cache': 'internal'},
        })
        self.assertEqual(status, 400)
        status, _ = self._req('POST', '/api/setup/validate-quota', {
            'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'storage_mode': 'internal',
        })
        self.assertEqual(status, 400)

        # 2) 256G Storage Edition supports internal-only (no TF card required!) and hybrid dual-storage
        def run_storage_server():
            st = self.mod.WizardState(
                source_dir=REPO, data_mount='/mnt/mmc', target_port=8080, wizard_port=0,
                demo=True, demo_edition='storage',
            )
            srv = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st))
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            return st, srv.server_address[1]

        def req(port, method, path, body=None):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            hdrs = {}
            raw_b = None
            if body is not None:
                raw_b = json.dumps(body).encode('utf-8')
                hdrs['Content-Type'] = 'application/json'
            conn.request(method, path, body=raw_b, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp.status, data

        _, p_int = run_storage_server()
        status, raw = req(p_int, 'GET', '/api/setup/cards')
        self.assertEqual(status, 200)
        scards = json.loads(raw)
        self.assertTrue(scards['internal_storage']['eligible'])
        self.assertEqual(scards['supported_modes'], ['card', 'internal', 'hybrid'])
        self.assertEqual(scards['internal_storage']['os_reserve_gib'], 8)
        self.assertEqual(scards['internal_storage']['allocatable_gib'], 192)

        # Internal-only install works WITHOUT formatting/mounting TF card!
        status, raw = req(p_int, 'POST', '/api/setup/storage-plan', {'storage_mode': 'internal'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['allocation']['usable_gib'], 192)
        # Exceeding 192 GiB internal allocatable fails (64 + 129 = 193 > 192, 8 GiB OS reserve strictly enforced!)
        status, raw = req(p_int, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'internal', 'size_gb': 64, 'archive_gb': 129, 'drive_gb': 40,
        })
        self.assertEqual(status, 400)
        self.assertIn('8 GiB', raw.decode('utf-8'))
        # Valid internal-only install completes cleanly
        status, _ = req(p_int, 'POST', '/api/setup/install', {
            'mode': 'apply', 'storage_mode': 'internal', 'size_gb': 64, 'archive_gb': 100, 'drive_gb': 40,
            'port': 8080, 'auto_password': True,
        })
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw = req(p_int, 'GET', '/api/setup/progress')
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertEqual(snap['result']['storage_mode'], 'internal')

        # Hybrid mode on 256G Storage Edition: USB+cache on internal, archive on 119 GiB TF card
        _, p_hyb = run_storage_server()
        req(p_hyb, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'})
        roles = {'img': 'internal', 'archive': 'card', 'cache': 'internal'}
        status, raw = req(p_hyb, 'POST', '/api/setup/storage-plan', {
            'storage_mode': 'hybrid', 'roles': roles,
        })
        self.assertEqual(status, 200)
        plan = json.loads(raw)
        self.assertEqual(plan['storage_mode'], 'hybrid')
        self.assertTrue(plan['allocation']['split_img_archive'])
        # 128G USB on internal + 119G archive on 119G TF card (total 247G across 2 pools!) succeeds
        status, raw = req(p_hyb, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'hybrid', 'roles': roles, 'size_gb': 128, 'archive_gb': 119, 'drive_gb': 40,
        })
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['ok'])
        # 120G archive > 119G TF card fails
        status, raw = req(p_hyb, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'hybrid', 'roles': roles, 'size_gb': 64, 'archive_gb': 120, 'drive_gb': 40,
        })
        self.assertEqual(status, 400)
        self.assertIn('外置 TF 卡', raw.decode('utf-8'))
        status, _ = req(p_hyb, 'POST', '/api/setup/install', {
            'mode': 'apply', 'storage_mode': 'hybrid', 'roles': roles,
            'size_gb': 96, 'archive_gb': 100, 'drive_gb': 40, 'port': 8080, 'auto_password': True,
        })
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw = req(p_hyb, 'GET', '/api/setup/progress')
            snap2 = json.loads(raw)
            if snap2['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap2['state'], 'done')
        self.assertEqual(snap2['result']['storage_mode'], 'hybrid')
        self.assertEqual(snap2['result']['roles'], roles)

    def test_incompatible_legacy_install_requires_overwrite_or_confirmed_clean(self):
        legacy_info = {
            'exists': True, 'compatible': False, 'incompatible': True, 'status': 'incompatible',
            'detected_version': '2.8.42',
            'issues': ['缺少 SentryPod 安装清单（属于早期主线或手动部署版本）', 'storage.json 含旧版配置（archive_gib=0）'],
            'paths': ['/opt/tesla-sentry', '/etc/tesla-sentry.conf'],
            'has_conf': True, 'has_app': True, 'has_marker': False, 'has_data': True, 'has_recordings': True,
        }
        # 1) Test overwrite flow on incompatible existing install
        st_ow = self.mod.WizardState(source_dir=REPO, demo=True, demo_existing=legacy_info)
        srv_ow = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st_ow))
        t_ow = threading.Thread(target=srv_ow.serve_forever, daemon=True)
        t_ow.start()
        self.addCleanup(srv_ow.server_close)
        self.addCleanup(srv_ow.shutdown)

        def req(port, method, path, body=None):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            hdrs = {}
            raw = None
            if body is not None:
                raw = json.dumps(body).encode('utf-8')
                hdrs['Content-Type'] = 'application/json'
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp.status, data

        port_ow = srv_ow.server_address[1]
        status, raw = req(port_ow, 'GET', '/api/setup/env')
        self.assertEqual(status, 200)
        env = json.loads(raw)
        self.assertEqual(env['existing_install']['status'], 'incompatible')
        self.assertEqual(len(env['existing_install']['issues']), 2)

        # Plain apply without clean confirmation must be rejected (400)
        req(port_ow, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'})
        status, raw = req(port_ow, 'POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'port': 8080, 'auto_password': True,
        })
        self.assertEqual(status, 400)
        self.assertIn('覆盖安装', raw.decode('utf-8'))

        # Overwrite mode succeeds cleanly
        status, _ = req(port_ow, 'POST', '/api/setup/install', {'mode': 'overwrite', 'port': 8080})
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw = req(port_ow, 'GET', '/api/setup/progress')
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertEqual(snap['result']['mode'], 'overwrite')

        # 2) Test clean reinstall flow with explicit confirmation
        st_cl = self.mod.WizardState(source_dir=REPO, demo=True, demo_existing=legacy_info)
        srv_cl = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st_cl))
        t_cl = threading.Thread(target=srv_cl.serve_forever, daemon=True)
        t_cl.start()
        self.addCleanup(srv_cl.server_close)
        self.addCleanup(srv_cl.shutdown)
        port_cl = srv_cl.server_address[1]
        req(port_cl, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'})
        status, _ = req(port_cl, 'POST', '/api/setup/install', {
            'mode': 'apply', 'existing_action': 'clean', 'confirm_clean': True,
            'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'port': 8080, 'auto_password': True,
        })
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw = req(port_cl, 'GET', '/api/setup/progress')
            snap2 = json.loads(raw)
            if snap2['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap2['state'], 'done')
        self.assertTrue(any(s['id'] == 'clean' for s in snap2['steps']))

        # 3) Immediate cleanup endpoint frees existing install right away before Step 2
        st_imm = self.mod.WizardState(source_dir=REPO, demo=True, demo_existing=legacy_info)
        srv_imm = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st_imm))
        t_imm = threading.Thread(target=srv_imm.serve_forever, daemon=True)
        t_imm.start()
        self.addCleanup(srv_imm.server_close)
        self.addCleanup(srv_imm.shutdown)
        port_imm = srv_imm.server_address[1]
        status, _ = req(port_imm, 'POST', '/api/setup/clean-existing', {'confirm': 'NO'})
        self.assertEqual(status, 400)
        status, raw = req(port_imm, 'POST', '/api/setup/clean-existing', {'confirm': 'CLEAR'})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)['existing_install']['exists'])
        status, raw = req(port_imm, 'GET', '/api/setup/env')
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)['existing_install']['exists'])

    def test_detect_existing_install_marks_card_data_only_on_fresh_host(self):
        inst_mod = load_mod('scripts/install-f50.py', 'install_f50_card_only')
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'mnt/mmc/tesla-sentry').mkdir(parents=True)
        det = inst_mod.detect_existing_install(root=root, data_mount='/mnt/mmc')
        self.assertTrue(det['exists'])
        self.assertTrue(det['card_data_only'])
        self.assertFalse(det['has_app'])
        self.assertFalse(det['has_conf'])
        # Once host app exists too, card_data_only must be False
        (root / 'opt/tesla-sentry').mkdir(parents=True)
        det2 = inst_mod.detect_existing_install(root=root, data_mount='/mnt/mmc')
        self.assertTrue(det2['exists'])
        self.assertFalse(det2['card_data_only'])

    def test_async_format_card_progress_endpoint_streams_and_completes(self):
        # Protected disk and wrong confirmation must be rejected upfront with 400
        status, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk0', 'confirm': 'mmcblk0', 'async': True})
        self.assertEqual(status, 400)
        status, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'wrong', 'async': True})
        self.assertEqual(status, 400)

        status, raw = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1', 'async': True})
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(raw)['state'], 'running')

        seen_pcts = []
        snap = {}
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            st, raw_p = self._req('GET', '/api/setup/cards/format-progress')
            self.assertEqual(st, 200)
            snap = json.loads(raw_p)
            seen_pcts.append(snap['percent'])
            if snap['state'] != 'running':
                break
            time.sleep(0.05)
        self.assertEqual(snap['state'], 'done')
        self.assertEqual(snap['percent'], 100)
        self.assertEqual(seen_pcts, sorted(seen_pcts))
        _, raw_c = self._req('GET', '/api/setup/cards')
        self.assertIsNotNone(json.loads(raw_c)['mounted'])

    def test_download_font_falls_back_across_mirrors_and_validates_ttf_magic(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        st = self.mod.WizardState(source_dir=REPO, root=root, demo=False)
        calls = []

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self.close()

        def fake_open(req, timeout=45):
            url = req.full_url
            calls.append(url)
            if 'bad-ssl' in url:
                raise OSError('SSL: CERTIFICATE_VERIFY_FAILED')
            if 'html-err' in url:
                return FakeResp(b'<html>502 Bad Gateway</html>' * 100)
            return FakeResp(b'\x00\x01\x00\x00' + b'A' * 4096)

        ok = st._download_font(
            urls=['https://bad-ssl.example/f.ttf', 'https://html-err.example/f.ttf', 'https://good-mirror.example/f.ttf'],
            min_bytes=1024,
            opener=fake_open,
        )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 3)
        dst = root / 'opt/tesla-sentry/fonts/NotoSansSC.ttf'
        self.assertTrue(dst.is_file())
        self.assertEqual(dst.read_bytes()[:4], b'\x00\x01\x00\x00')
        self.assertFalse(dst.with_name('NotoSansSC.ttf.part').exists())

    def test_host_installer_scripts_present_and_well_formed(self):
        bat = (REPO / 'scripts/SentryPod-Installer.bat').read_bytes()
        self.assertFalse(bat.startswith(b'\xef\xbb\xbf'), '.bat must not have UTF-8 BOM')
        self.assertIn(b'\r\n', bat)
        self.assertNotIn(b'\n', bat.replace(b'\r\n', b''), '.bat must use CRLF')
        bat_txt = bat.decode('utf-8')
        self.assertIn('--wizard-daemon', bat_txt)
        self.assertIn('--wizard --wizard-port', bat_txt)
        self.assertIn('StrictHostKeyChecking=no', bat_txt)
        # First 9 lines (cmd.exe stub before marker) must be pure ASCII to avoid CP65001 cmd seek bugs
        stub = bat_txt.split('#___TSF_PS1_START___', 1)[0]
        self.assertTrue(all(ord(ch) < 128 for ch in stub), 'cmd.exe stub must be pure ASCII')

        ps1_txt = (REPO / 'scripts/install-f50.ps1').read_text(encoding='utf-8')
        self.assertIn('--wizard-daemon', ps1_txt)
        self.assertIn('--wizard --wizard-port', ps1_txt)
        self.assertIn('StrictHostKeyChecking=no', ps1_txt)

        sh_raw = (REPO / 'scripts/install-from-host.sh').read_bytes()
        self.assertNotIn(b'\r\n', sh_raw, 'POSIX sh installer must use LF')
        sh_txt = sh_raw.decode('utf-8')
        self.assertIn('/dev/tty', sh_txt)
        self.assertIn('--wizard-daemon', sh_txt)
        self.assertIn('--wizard --wizard-port', sh_txt)
        self.assertIn('shasum -a 256', sh_txt)

    def test_ensure_runtime_pkgs_runs_apk_fix_when_liblzma_is_broken(self):
        st = self.mod.WizardState(source_dir=REPO, demo=False)
        streamed = []
        runtime_checks = iter([False, False, True])

        def fake_stream(cmd, timeout=180):
            streamed.append(list(cmd))
            return ''

        with patch.object(self.mod.shutil, 'which', side_effect=lambda name: '/sbin/apk' if name == 'apk' else None), \
             patch.object(self.mod.subprocess, 'run', return_value=types.SimpleNamespace(returncode=0, stdout='')), \
             patch.object(st, '_python_runtime_ok', side_effect=lambda: next(runtime_checks)), \
             patch.object(st, '_run_cmd_stream', side_effect=fake_stream):
            st._ensure_runtime_pkgs()
        self.assertIn(['apk', 'fix'], streamed)

    def test_wizard_embedded_js_syntax(self):
        m = re.search(r'<script>(.*?)</script>', self.mod.WIZARD_HTML, re.S)
        self.assertIsNotNone(m)
        if not subprocess.run(['node', '-v'], capture_output=True).returncode == 0:
            self.skipTest('node not available')
        res = subprocess.run(
            ['node', '-e', 'const vm=require("vm");let s="";process.stdin.on("data",d=>s+=d);process.stdin.on("end",()=>{new vm.Script(s);});'],
            input=m.group(1), text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stderr)


class PackagingBuildersTest(unittest.TestCase):
    def test_build_run_installer_creates_valid_self_extracting_archive(self):
        mod = load_mod('scripts/build-run-installer.py', 'build_run_test')
        td = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = td / 'sentrypod-test.run'
        res = mod.build_run(REPO, out, allow_dirty=True)
        self.assertRegex(res['version'], r'^\d+\.\d+\.\d+$')
        self.assertNotEqual(res['version'], '0.0.0')
        self.assertTrue(out.is_file())
        self.assertTrue(out.with_suffix('.run.sha256').is_file())
        bat_out = td / 'SentryPod-Installer.bat'
        self.assertTrue(bat_out.is_file())
        self.assertIn(b'\r\n', bat_out.read_bytes())
        self.assertLess(res['bytes'], 1536 * 1024, 'source .run installer should stay compact (<1.5 MiB)')

        raw = out.read_bytes()
        marker = b'__TSF_PAYLOAD_BELOW__\n'
        idx = raw.index(marker)
        header = raw[:idx + len(marker)]
        payload = raw[idx + len(marker):]
        self.assertNotIn(b'\r\n', header)
        m_line = re.search(rb'PAYLOAD_LINE=(\d+)', header)
        self.assertIsNotNone(m_line)
        self.assertEqual(int(m_line.group(1)), header.count(b'\n') + 1)
        m_sha = re.search(rb'PAYLOAD_SHA256="([0-9a-f]{64})"', header)
        self.assertEqual(m_sha.group(1).decode(), hashlib.sha256(payload).hexdigest())

        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as tf:
            names = set(tf.getnames())
            for req in ('bootstrap-f50.sh', 'install.sh', 'sentry-viewer.py', 'scripts/mu300-usb-boot.py',
                        'scripts/prepare-card.py', 'scripts/setup-wizard.py', 'openwrt/init.d/tesla-viewer'):
                self.assertIn(req, names)
                self.assertEqual(tf.getmember(req).mode, 0o755)
            for mf_name in ('version.json', 'version.json.sig'):
                self.assertIn(mf_name, names)
                self.assertEqual(tf.extractfile(mf_name).read(), (REPO / mf_name).read_bytes())


if __name__ == '__main__':
    unittest.main()
