"""Unit tests for TF card guardrails, Web setup wizard API/security, .run builder, and OpenWrt .apk staging."""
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

    def test_recommend_allocation_valid_across_card_sizes(self):
        for gib in (24, 58, 116, 232, 465):
            rec = self.mod.recommend_allocation(gib * GIB, gib * GIB)
            self.assertTrue(rec['compatible'], f'expected compatible for {gib} GiB')
            for name, p in rec['presets'].items():
                self.assertLessEqual(p['required_gb'], gib, f'{name} exceeded {gib} GiB')
                self.assertLessEqual(p['drive_gb'], p['archive_gb'])
                self.assertTrue(1 <= p['size_gb'] <= 128)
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
        self.assertEqual(hyb['max_usb_gb'], 128)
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
            token='246810', token_file='', demo=True,
        )
        self.server = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(self.state))
        self.port = self.server.server_address[1]
        self.state.wizard_port = self.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = ''

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _req(self, method, path, body=None, use_cookie=True):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {}
        if use_cookie and self.cookie:
            headers['Cookie'] = self.cookie
        raw = None
        if body is not None:
            raw = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        sc = resp.getheader('Set-Cookie')
        if sc:
            self.cookie = sc.split(';', 1)[0]
        conn.close()
        return resp.status, data, resp.getheader('Set-Cookie')

    def test_pin_auth_and_end_to_end_demo_flow(self):
        status, html_bytes, _ = self._req('GET', '/', use_cookie=False)
        self.assertEqual(status, 200)
        self.assertIn('SentryPod 安装向导', html_bytes.decode('utf-8'))

        # Unauthenticated calls must be rejected
        status, _, _ = self._req('GET', '/api/setup/env', use_cookie=False)
        self.assertEqual(status, 401)
        status, _, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'}, use_cookie=False)
        self.assertEqual(status, 401)

        # Wrong PIN fails; right PIN unlocks with HttpOnly cookie
        status, _, _ = self._req('POST', '/api/setup/unlock', {'pin': '000000'}, use_cookie=False)
        self.assertEqual(status, 403)
        status, _, sc = self._req('POST', '/api/setup/unlock', {'pin': '246810'}, use_cookie=False)
        self.assertEqual(status, 200)
        self.assertIn('HttpOnly', sc)

        # Step 1 & 2: env + cards
        status, raw, _ = self._req('GET', '/api/setup/env')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['can_proceed'])

        status, raw, _ = self._req('GET', '/api/setup/cards')
        cards = json.loads(raw)
        self.assertEqual([c['name'] for c in cards['external_cards']], ['mmcblk1'])
        self.assertEqual([c['name'] for c in cards['protected_disks']], ['mmcblk0'])
        self.assertIsNone(cards['mounted'])

        # Format guardrail check: protected disk & wrong confirm must fail
        status, _, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk0', 'confirm': 'mmcblk0'})
        self.assertEqual(status, 400)
        status, _, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'wrong'})
        self.assertEqual(status, 400)

        # Format mmcblk1 succeeds and mounts
        status, raw, _ = self._req('POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'})
        self.assertEqual(status, 200)
        self.assertIsNotNone(json.loads(raw)['mounted'])

        # Step 3: quota validation
        status, raw, _ = self._req('POST', '/api/setup/validate-quota', {'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['ok'])

        # Step 4 & 5: blank password defaults to 'admin' (no random 24-char password); short custom password rejected
        status_bad, _, _ = self._req('POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12,
            'port': 8080, 'auto_password': False, 'password': '123', 'install_font': True,
        })
        self.assertEqual(status_bad, 400)

        status, _, _ = self._req('POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12,
            'port': 8080, 'auto_password': False, 'password': '', 'install_font': True,
        })
        self.assertEqual(status, 202)
        deadline = time.monotonic() + 8
        snap = {}
        while time.monotonic() < deadline:
            _, raw, _ = self._req('GET', '/api/setup/progress')
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertTrue(snap['completed'])
        self.assertIn('admin', snap['result']['password_display'])
        self.assertFalse(snap['result']['password_generated'])

        # After completion, mutating endpoints must be locked with 410 Gone
        status, _, _ = self._req('POST', '/api/setup/install', {'mode': 'apply'})
        self.assertEqual(status, 410)

    def test_standard_edition_blocks_internal_and_hybrid_while_storage_edition_supports_both(self):
        # 1) Default demo is 64G Standard Edition: internal & hybrid MUST be rejected
        status, _, _ = self._req('POST', '/api/setup/unlock', {'pin': '246810'}, use_cookie=False)
        self.assertEqual(status, 200)
        status, raw, _ = self._req('GET', '/api/setup/cards')
        cards = json.loads(raw)
        self.assertFalse(cards['internal_storage']['eligible'])
        self.assertEqual(cards['supported_modes'], ['card'])

        status, raw, _ = self._req('POST', '/api/setup/storage-plan', {'storage_mode': 'internal'})
        self.assertEqual(status, 400)
        self.assertIn('普通版', raw.decode('utf-8'))
        status, raw, _ = self._req('POST', '/api/setup/storage-plan', {
            'storage_mode': 'hybrid', 'roles': {'img': 'internal', 'archive': 'card', 'cache': 'internal'},
        })
        self.assertEqual(status, 400)
        status, _, _ = self._req('POST', '/api/setup/validate-quota', {
            'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'storage_mode': 'internal',
        })
        self.assertEqual(status, 400)

        # 2) 256G Storage Edition supports internal-only (no TF card required!) and hybrid dual-storage
        def run_storage_server(token):
            st = self.mod.WizardState(
                source_dir=REPO, data_mount='/mnt/mmc', target_port=8080, wizard_port=0,
                token=token, token_file='', demo=True, demo_edition='storage',
            )
            srv = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st))
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            return st, srv.server_address[1]

        def req(port, method, path, body=None, cookie=''):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            hdrs = {'Cookie': cookie} if cookie else {}
            raw_b = None
            if body is not None:
                raw_b = json.dumps(body).encode('utf-8')
                hdrs['Content-Type'] = 'application/json'
            conn.request(method, path, body=raw_b, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            sc = resp.getheader('Set-Cookie') or ''
            conn.close()
            return resp.status, data, sc.split(';', 1)[0] if sc else cookie

        _, p_int = run_storage_server('112233')
        status, _, ck = req(p_int, 'POST', '/api/setup/unlock', {'pin': '112233'})
        self.assertEqual(status, 200)
        status, raw, _ = req(p_int, 'GET', '/api/setup/cards', cookie=ck)
        scards = json.loads(raw)
        self.assertTrue(scards['internal_storage']['eligible'])
        self.assertEqual(scards['supported_modes'], ['card', 'internal', 'hybrid'])
        self.assertEqual(scards['internal_storage']['os_reserve_gib'], 8)
        self.assertEqual(scards['internal_storage']['allocatable_gib'], 192)

        # Internal-only install works WITHOUT formatting/mounting TF card!
        status, raw, _ = req(p_int, 'POST', '/api/setup/storage-plan', {'storage_mode': 'internal'}, cookie=ck)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['allocation']['usable_gib'], 192)
        # Exceeding 192 GiB internal allocatable fails (64 + 129 = 193 > 192, 8 GiB OS reserve strictly enforced!)
        status, raw, _ = req(p_int, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'internal', 'size_gb': 64, 'archive_gb': 129, 'drive_gb': 40,
        }, cookie=ck)
        self.assertEqual(status, 400)
        self.assertIn('8 GiB', raw.decode('utf-8'))
        # Valid internal-only install completes cleanly
        status, _, _ = req(p_int, 'POST', '/api/setup/install', {
            'mode': 'apply', 'storage_mode': 'internal', 'size_gb': 64, 'archive_gb': 100, 'drive_gb': 40,
            'port': 8080, 'auto_password': True,
        }, cookie=ck)
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw, _ = req(p_int, 'GET', '/api/setup/progress', cookie=ck)
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertEqual(snap['result']['storage_mode'], 'internal')

        # Hybrid mode on 256G Storage Edition: USB+cache on internal, archive on 119 GiB TF card
        _, p_hyb = run_storage_server('445566')
        _, _, ck2 = req(p_hyb, 'POST', '/api/setup/unlock', {'pin': '445566'})
        req(p_hyb, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'}, cookie=ck2)
        roles = {'img': 'internal', 'archive': 'card', 'cache': 'internal'}
        status, raw, _ = req(p_hyb, 'POST', '/api/setup/storage-plan', {
            'storage_mode': 'hybrid', 'roles': roles,
        }, cookie=ck2)
        self.assertEqual(status, 200)
        plan = json.loads(raw)
        self.assertEqual(plan['storage_mode'], 'hybrid')
        self.assertTrue(plan['allocation']['split_img_archive'])
        # 128G USB on internal + 119G archive on 119G TF card (total 247G across 2 pools!) succeeds
        status, raw, _ = req(p_hyb, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'hybrid', 'roles': roles, 'size_gb': 128, 'archive_gb': 119, 'drive_gb': 40,
        }, cookie=ck2)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)['ok'])
        # 120G archive > 119G TF card fails
        status, raw, _ = req(p_hyb, 'POST', '/api/setup/validate-quota', {
            'storage_mode': 'hybrid', 'roles': roles, 'size_gb': 64, 'archive_gb': 120, 'drive_gb': 40,
        }, cookie=ck2)
        self.assertEqual(status, 400)
        self.assertIn('外置 TF 卡', raw.decode('utf-8'))
        status, _, _ = req(p_hyb, 'POST', '/api/setup/install', {
            'mode': 'apply', 'storage_mode': 'hybrid', 'roles': roles,
            'size_gb': 96, 'archive_gb': 100, 'drive_gb': 40, 'port': 8080, 'auto_password': True,
        }, cookie=ck2)
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw, _ = req(p_hyb, 'GET', '/api/setup/progress', cookie=ck2)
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
        st_ow = self.mod.WizardState(source_dir=REPO, demo=True, token='135790', token_file=None, demo_existing=legacy_info)
        srv_ow = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st_ow))
        t_ow = threading.Thread(target=srv_ow.serve_forever, daemon=True)
        t_ow.start()
        self.addCleanup(srv_ow.server_close)
        self.addCleanup(srv_ow.shutdown)

        def req(port, method, path, body=None, cookie=''):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            hdrs = {'Cookie': cookie} if cookie else {}
            raw = None
            if body is not None:
                raw = json.dumps(body).encode('utf-8')
                hdrs['Content-Type'] = 'application/json'
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            sc = resp.getheader('Set-Cookie') or ''
            conn.close()
            return resp.status, data, sc.split(';', 1)[0] if sc else cookie

        port_ow = srv_ow.server_address[1]
        status, _, ck = req(port_ow, 'POST', '/api/setup/unlock', {'pin': '135790'})
        self.assertEqual(status, 200)
        status, raw, _ = req(port_ow, 'GET', '/api/setup/env', cookie=ck)
        env = json.loads(raw)
        self.assertEqual(env['existing_install']['status'], 'incompatible')
        self.assertEqual(len(env['existing_install']['issues']), 2)

        # Plain apply without clean confirmation must be rejected (400)
        req(port_ow, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'}, cookie=ck)
        status, raw, _ = req(port_ow, 'POST', '/api/setup/install', {
            'mode': 'apply', 'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'port': 8080, 'auto_password': True,
        }, cookie=ck)
        self.assertEqual(status, 400)
        self.assertIn('覆盖安装', raw.decode('utf-8'))

        # Overwrite mode succeeds cleanly
        status, _, _ = req(port_ow, 'POST', '/api/setup/install', {'mode': 'overwrite', 'port': 8080}, cookie=ck)
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw, _ = req(port_ow, 'GET', '/api/setup/progress', cookie=ck)
            snap = json.loads(raw)
            if snap['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap['state'], 'done')
        self.assertEqual(snap['result']['mode'], 'overwrite')

        # 2) Test clean reinstall flow with explicit confirmation
        st_cl = self.mod.WizardState(source_dir=REPO, demo=True, token='246802', token_file=None, demo_existing=legacy_info)
        srv_cl = self.mod.ThreadingHTTPServer(('127.0.0.1', 0), self.mod.make_handler(st_cl))
        t_cl = threading.Thread(target=srv_cl.serve_forever, daemon=True)
        t_cl.start()
        self.addCleanup(srv_cl.server_close)
        self.addCleanup(srv_cl.shutdown)
        port_cl = srv_cl.server_address[1]
        _, _, ck2 = req(port_cl, 'POST', '/api/setup/unlock', {'pin': '246802'})
        req(port_cl, 'POST', '/api/setup/cards/format', {'disk': 'mmcblk1', 'confirm': 'mmcblk1'}, cookie=ck2)
        status, _, _ = req(port_cl, 'POST', '/api/setup/install', {
            'mode': 'apply', 'existing_action': 'clean', 'confirm_clean': True,
            'size_gb': 64, 'archive_gb': 34, 'drive_gb': 12, 'port': 8080, 'auto_password': True,
        }, cookie=ck2)
        self.assertEqual(status, 202)
        for _ in range(60):
            _, raw, _ = req(port_cl, 'GET', '/api/setup/progress', cookie=ck2)
            snap2 = json.loads(raw)
            if snap2['state'] != 'running':
                break
            time.sleep(0.1)
        self.assertEqual(snap2['state'], 'done')
        self.assertTrue(any(s['id'] == 'clean' for s in snap2['steps']))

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
                        'scripts/prepare-card.py', 'scripts/setup-wizard.py', 'openwrt/init.d/tesla-setup'):
                self.assertIn(req, names)
                self.assertEqual(tf.getmember(req).mode, 0o755)
            for mf_name in ('version.json', 'version.json.sig'):
                self.assertIn(mf_name, names)
                self.assertEqual(tf.extractfile(mf_name).read(), (REPO / mf_name).read_bytes())

    def test_build_openwrt_apk_staging_layout_and_luci_assets(self):
        mod = load_mod('scripts/build-openwrt-apk.py', 'build_apk_test')
        td = Path(self.enterContext(tempfile.TemporaryDirectory()))
        res = mod.build_apk(REPO, '', stage_only=str(td / 'stage'))
        stage = Path(res['stage_dir'])
        rootfs = stage / 'rootfs'
        self.assertTrue((rootfs / 'etc/init.d/tesla-setup').is_file())
        self.assertTrue((rootfs / 'usr/share/tesla-sentry-installer/scripts/setup-wizard.py').is_file())
        menu = json.loads((rootfs / 'usr/share/luci/menu.d/luci-app-tesla-sentry.json').read_text(encoding='utf-8'))
        self.assertIn('admin/services/tesla-sentry', menu)
        acl = json.loads((rootfs / 'usr/share/rpcd/acl.d/luci-app-tesla-sentry.json').read_text(encoding='utf-8'))
        self.assertIn('luci-app-tesla-sentry', acl)
        self.assertTrue((rootfs / 'www/luci-static/resources/view/tesla-sentry/status.js').is_file())
        meta = json.loads((stage / 'metadata.json').read_text(encoding='utf-8'))
        self.assertEqual(meta['name'], 'sentrypod')
        self.assertIn('tesla-sentry-f50', meta.get('replaces', []))
        self.assertIn('e2fsprogs', meta['depends'])
        self.assertIn('python3', meta['depends'])
        for script_path in (rootfs / 'etc/init.d/tesla-setup', stage / 'post-install', stage / 'pre-deinstall'):
            self.assertNotIn(b'\r\n', script_path.read_bytes())


if __name__ == '__main__':
    unittest.main()
