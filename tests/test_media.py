import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from engine import Runner
from model import BASE, MediaFile, Settings

class MediaTests(unittest.TestCase):
    def setUp(self):
        if not all((BASE / 'bin' / name).exists() for name in ('ffmpeg.exe', 'ffprobe.exe')):
            self.skipTest('Place ffmpeg.exe and ffprobe.exe in bin to run media conversion tests.')
        root = BASE / 'tests' / 'tmp'
        root.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.root = Path(self.tmp.name)
        self.output = self.root / 'output'
        self.output.mkdir()
        self.runner = Runner(BASE)

    def tearDown(self):
        self.tmp.cleanup()

    def test_transparent_webp_normalized_to_photo(self):
        path = self.root / '透明图片.webp'
        Image.new('RGBA', (3000, 1800), (200, 30, 40, 100)).save(path)
        media = MediaFile.read(path)
        target = self.runner.prepare(media, self.output, Settings(), 1)
        with Image.open(target) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.mode, 'RGB')
            self.assertEqual(image.size, (2560, 1536))
        self.assertTrue(media.unchanged())

    def make_video(self, name, codec):
        path = self.root / name
        result = subprocess.run([str(BASE / 'bin' / 'ffmpeg.exe'), '-v', 'error', '-y', '-f', 'lavfi',
            '-i', 'color=c=blue:s=160x120:d=0.4', '-an', '-c:v', codec, '-pix_fmt', 'yuv420p', str(path)],
            capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        return MediaFile.read(path)

    def check_video(self, target):
        result = subprocess.run([str(BASE / 'bin' / 'ffprobe.exe'), '-v', 'error', '-show_streams',
            '-of', 'json', str(target)], capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        info = json.loads(result.stdout)
        self.assertEqual(info['streams'][0]['codec_name'], 'h264')
        content = target.read_bytes()
        self.assertLess(content.index(b'moov'), content.index(b'mdat'))

    def test_mp4_remux_is_streamable(self):
        media = self.make_video('sample.mp4', 'libx264')
        self.check_video(self.runner.prepare(media, self.output, Settings(), 1))
        self.assertTrue(media.unchanged())

    def test_incompatible_video_transcodes(self):
        media = self.make_video('sample.mkv', 'mpeg4')
        self.check_video(self.runner.prepare(media, self.output, Settings(convert=True), 1))
        self.assertTrue(media.unchanged())

    def test_conversion_disabled_does_not_send_as_document(self):
        media = self.make_video('sample.mkv', 'mpeg4')
        with self.assertRaises(ValueError):
            self.runner.prepare(media, self.output, Settings(convert=False), 1)

if __name__ == '__main__':
    unittest.main(verbosity=2)
