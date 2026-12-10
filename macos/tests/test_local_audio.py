import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mutagen
from mutagen.flac import FLAC, Picture
from tunefree_backend import cli, audio, local_audio

class LocalAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ff = audio.require_ffmpeg()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.src = self.root/'网易云'/'歌手-歌曲.flac'
        self.src.parent.mkdir()
        subprocess.run([self.ff, '-v','error','-f','lavfi','-i','sine=frequency=440:duration=0.3',str(self.src)], check=True)
        tags = FLAC(self.src)
        tags['title'] = '测试歌曲'; tags['artist'] = '测试歌手'; tags['album'] = '测试专辑'
        tags['comment'] = '163 key (test source marker only)'
        picture = Picture(); picture.type=3; picture.mime='image/png'
        picture.data=(Path(__file__).parents[2]/'assets/icon.png').read_bytes()
        tags.add_picture(picture); tags.save()
        self.before = hashlib.sha256(self.src.read_bytes()).hexdigest()

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.src.read_bytes()).hexdigest(), self.before)
        self.temp.cleanup()

    def run_cli(self, fmt, extra=()):
        log=io.StringIO()
        with contextlib.redirect_stdout(log):
            code=cli.main(['--json','-i',str(self.src.parent),'-o',str(self.root/'out'),'--output-format',fmt,'--verify','-b','320k']+list(extra))
        return code,[json.loads(s) for s in log.getvalue().splitlines()]

    def test_format_and_source(self):
        self.assertEqual(local_audio.inspect(str(self.src))['source'],'网易云音乐')
        renamed=self.src.with_suffix('.mp3'); renamed.write_bytes(self.src.read_bytes())
        self.assertEqual(local_audio.inspect(str(renamed))['format'],'flac')

    def test_all_outputs(self):
        for fmt in ('mp3','flac','wav','original','both'):
            code, events=self.run_cli(fmt)
            self.assertEqual(code,0,events)
            out=next(e['output'] for e in events if e['event'] in ('transcode-ok','transcode-skip'))
            self.assertIsNotNone(mutagen.File(out))
            if fmt=='original': self.assertEqual(Path(out).read_bytes(),self.src.read_bytes())
        flac=FLAC(next((self.root/'out/flac').glob('*.flac')))
        self.assertEqual(flac['title'],['测试歌曲']); self.assertTrue(flac.pictures)
        mp3=mutagen.File(next((self.root/'out/mp3').glob('*.mp3')))
        self.assertEqual(str(mp3.tags['TIT2']),'测试歌曲')
        self.assertTrue(mp3.tags.getall('APIC'))

    def test_mixed_failure_and_skip(self):
        (self.src.parent/'protected.ncm').write_bytes(b'CTENFDAM'+bytes(32))
        (self.src.parent/'bad.mp3').write_bytes(b'bad')
        code,events=self.run_cli('mp3'); self.assertEqual(code,0)
        result=events[-1]['result']; self.assertEqual(result['decrypt_failed'],2)
        code,events=self.run_cli('mp3'); self.assertEqual(events[-1]['result']['mp3_skipped'],1)
        self.assertFalse(list((self.root/'out').rglob('.tunefree-*')))

    def test_mixed_qq_and_plain_without_network(self):
        from tunefree_backend.qmc1 import Qmc1Cipher
        encrypted = self.src.parent/'QQ测试.qmcflac'
        encrypted.write_bytes(Qmc1Cipher().decrypt(self.src.read_bytes()))
        with patch('socket.socket', side_effect=AssertionError('禁止联网')):
            code, events = self.run_cli('mp3')
        self.assertEqual(code, 0, events)
        self.assertEqual(events[-1]['result']['mp3_ok'], 2)
        for path in (self.root/'out/mp3').glob('*.mp3'):
            self.assertAlmostEqual(mutagen.File(path).info.bitrate, 320000, delta=1000)

    def test_mislabeled_conversion(self):
        other = self.src.with_suffix('.mp3')
        other.write_bytes(self.src.read_bytes())
        code, events = self.run_cli('wav')
        self.assertEqual(code, 0, events)
        self.assertEqual(events[-1]['result']['mp3_ok'], 2)

    def test_cancel_does_not_count_import_as_completed_output(self):
        with patch.object(local_audio, 'execute', side_effect=KeyboardInterrupt):
            code, events = self.run_cli('mp3')
        self.assertEqual(code, 130)
        result = events[-1]['result']
        self.assertTrue(result['cancelled'])
        self.assertEqual(result['decrypted'], 1)
        self.assertEqual(result['files_completed'], 0)
        self.assertEqual(result['mp3_ok'], 0)
        self.assertFalse(list((self.root/'out').rglob('*.mp3')))

    def test_duplicate_names(self):
        other=self.src.parent/'sub'/self.src.name; other.parent.mkdir(); other.write_bytes(self.src.read_bytes())
        code,events=self.run_cli('mp3'); self.assertEqual(code,0)
        self.assertEqual(len(list((self.root/'out/mp3').glob('*.mp3'))),2)

if __name__=='__main__': unittest.main()
