import dataclasses
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from model import Ledger, MediaFile, Settings, batches, delete_confirmed, make_tag, normalize_chat, scan
from engine import Cancelled, Runner

class FakeRunner(Runner):
    def __init__(self, base, mode='success', mutation=None):
        self.messages = []
        super().__init__(base, lambda k, v: self.messages.append((k, v)))
        self.mode = mode
        self.mutation = mutation
        self.sent = 0

    def command(self, args, logfile):
        self.sent += 1
        # Pending must already be durable before any send attempt.
        records = Ledger(self.base / 'history.json').records
        assert records and all(record['status'] == 'pending' for record in records.values())
        logfile.write_text('fake tdl upload output', encoding='utf-8')
        paths = [Path(args[i + 1]) for i, token in enumerate(args) if token == '--path']
        assert '--group' in args and '--photo' in args and '--rm' in args
        assert all(p.is_relative_to(self.base / 'work') for p in paths)
        if self.mode == 'cancel':
            raise Cancelled('simulated cancellation')
        if self.mode == 'success':
            if self.mutation:
                self.mutation()
            for path in paths:
                path.unlink()
        elif self.mode == 'partial':
            paths[0].unlink()
        # Simulate the tdl case where exit 0 does not mean all sends succeeded.
        return 0

class CoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent / 'tmp'
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.root = Path(self.tmp.name)
        self.base = self.root / 'runtime'
        (self.base / 'bin').mkdir(parents=True)
        for name in ('tdl.exe', 'ffmpeg.exe', 'ffprobe.exe'):
            (self.base / 'bin' / name).touch()
        self.source = self.root / '自有图片'
        self.source.mkdir()
        self.settings = Settings(source=str(self.source), chat='-1001234567890', delete=True)

    def tearDown(self):
        self.tmp.cleanup()

    def media(self, name='photo.png', folder=None):
        path = (folder or self.source) / name
        path.parent.mkdir(exist_ok=True)
        Image.new('RGBA', (160, 100), (20, 100, 160, 180)).save(path)
        return MediaFile.read(path)

    def test_chat_normalization_and_validation(self):
        self.assertEqual(normalize_chat('-1001234567890'), '1234567890')
        self.assertEqual(normalize_chat('https://t.me/my_channel'), '@my_channel')
        for invalid in ('', 'https://t.me/+invite', '--rm', '-123'):
            with self.assertRaises(ValueError):
                normalize_chat(invalid)

    def test_tags(self):
        self.assertEqual(make_tag('我的 旅行（2026）'), '#我的_旅行_2026')
        self.assertEqual(make_tag('2026'), '#相册_2026')

    def test_scan_filter_and_no_folder_mixing(self):
        for i in range(12):
            self.media(f'{i:02d}.png')
        self.media(folder=self.source / '子相册')
        (self.source / 'ignore.txt').write_text('text')
        files, skipped = scan(self.settings, self.base)
        albums = list(batches(files))
        self.assertEqual([len(items) for _, items in albums], [10, 2, 1])
        self.assertEqual(skipped, 1)
        self.assertEqual(len(scan(dataclasses.replace(self.settings, recursive=False), self.base)[0]), 12)

    def test_account_and_channel_isolate_history(self):
        media = self.media()
        ledger = Ledger(self.base / 'history.json')
        ledger.put([media], self.settings, 'confirmed')
        self.assertEqual(len(ledger.split([media], self.settings)[1]), 1)
        other = dataclasses.replace(self.settings, namespace='other')
        self.assertEqual(len(ledger.split([media], other)[0]), 1)

    def test_success_confirms_then_deletes_source(self):
        media = self.media()
        runner = FakeRunner(self.base)
        runner.run(self.settings, [media], {})
        self.assertFalse(media.path.exists())
        ledger = Ledger(self.base / 'history.json')
        self.assertEqual(ledger.records[media.key(self.settings)]['status'], 'confirmed')
        self.assertEqual([v for k, v in runner.messages if k == 'finished'][0]['deleted'], 1)

    def test_success_without_delete_and_duplicate_skipped(self):
        media = self.media()
        settings = dataclasses.replace(self.settings, delete=False)
        runner = FakeRunner(self.base)
        runner.run(settings, [media], {})
        self.assertTrue(media.path.exists())
        next_runner = FakeRunner(self.base)
        next_runner.run(settings, [media], {})
        self.assertEqual(next_runner.sent, 0)
        self.assertEqual([v for k, v in next_runner.messages if k == 'finished'][0]['skipped'], 1)

    def test_exit_zero_failure_preserves_source_and_blocks_retry(self):
        media = self.media()
        runner = FakeRunner(self.base, 'failure')
        runner.run(self.settings, [media], {})
        self.assertTrue(media.path.exists())
        self.assertEqual(Ledger(self.base / 'history.json').records[media.key(self.settings)]['status'], 'uncertain')
        retry = FakeRunner(self.base)
        retry.run(self.settings, [media], {})
        self.assertEqual(retry.sent, 0)

    def test_partial_cleanup_not_marked_success(self):
        media = [self.media('a.png'), self.media('b.png')]
        runner = FakeRunner(self.base, 'partial')
        runner.run(self.settings, media, {})
        self.assertTrue(all(m.path.exists() for m in media))
        self.assertTrue(all(r['status'] == 'uncertain' for r in Ledger(self.base / 'history.json').records.values()))

    def test_cancel_preserves_source(self):
        media = self.media()
        runner = FakeRunner(self.base, 'cancel')
        runner.run(self.settings, [media], {})
        self.assertTrue(media.path.exists())
        self.assertTrue(any(k == 'cancelled' for k, _ in runner.messages))

    def test_changed_source_never_deleted(self):
        media = self.media()
        runner = FakeRunner(self.base, mutation=lambda: media.path.write_bytes(b'changed source'))
        runner.run(self.settings, [media], {})
        self.assertTrue(media.path.exists())
        self.assertEqual([v for k, v in runner.messages if k == 'finished'][0]['deleted'], 0)

    def test_delete_rejects_wrong_root_and_changed_mtime(self):
        media = self.media()
        with self.assertRaises(ValueError):
            delete_confirmed(media, self.base, self.base)
        os.utime(media.path, ns=(media.mtime, media.mtime + 1_000_000))
        with self.assertRaises(ValueError):
            delete_confirmed(media, self.source, self.base)
        self.assertTrue(media.path.exists())

    def test_real_child_process_can_be_cancelled(self):
        runner = Runner(self.base)
        timer = threading.Timer(0.4, runner.stop)
        timer.start()
        try:
            with self.assertRaises(Cancelled):
                runner.command([sys.executable, '-c', 'import time; time.sleep(15)'], self.base / 'child.log')
        finally:
            timer.join()
        self.assertIsNone(runner.process)

    def test_corrupt_history_does_not_reset(self):
        (self.base / 'history.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            Ledger(self.base / 'history.json')

if __name__ == '__main__':
    unittest.main(verbosity=2)
