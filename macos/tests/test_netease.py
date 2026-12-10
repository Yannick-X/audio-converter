"""Synthetic NCM fixtures; no copyrighted audio or account credentials."""
import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tunefree_backend import audio,cli,netease
import mutagen


def make_ncm(payload, fmt, picture=b'', metadata=True):
    key=b'TuneFree Plus synthetic music key'
    enc_key=bytes(v^0x64 for v in netease.aes_ecb(b'neteasecloudmusic'+key,netease.CORE_KEY,encrypt=True))
    meta={'musicName':'网易云合成测试','artist':[['测试歌手甲',1],['测试歌手乙',2]],'album':'本地测试专辑','format':fmt,'albumPic':'https://must-not-fetch.invalid/cover.jpg'}
    enc_meta=b''
    if metadata:
        data=b'music:'+json.dumps(meta,ensure_ascii=False).encode()
        encoded=b"163 key(Don't modify):"+base64.b64encode(netease.aes_ecb(data,netease.META_KEY,encrypt=True))
        enc_meta=bytes(v^0x63 for v in encoded)
    return (netease.MAGIC+b'\x02\x00'+struct.pack('<I',len(enc_key))+enc_key+
            struct.pack('<I',len(enc_meta))+enc_meta+bytes(5)+
            struct.pack('<II',len(picture)+16,len(picture))+picture+bytes(16)+
            netease.xor_audio(payload,netease.key_mask(key)))


class NeteaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.ff=audio.require_ffmpeg()
        self.raw=self.root/'source.flac'
        subprocess.run([self.ff,'-v','error','-f','lavfi','-i','sine=frequency=330:duration=0.3',str(self.raw)],check=True)
        self.cover=(Path(__file__).parents[2]/'assets/icon.png').read_bytes()
        self.src=self.root/'网易云测试.ncm'
        self.src.write_bytes(make_ncm(self.raw.read_bytes(),'flac',self.cover))
        self.before=hashlib.sha256(self.src.read_bytes()).hexdigest()

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.src.read_bytes()).hexdigest(),self.before)
        self.temp.cleanup()

    def test_aes_external_nist_vector(self):
        plain=netease.aes_ecb(bytes.fromhex('69c4e0d86a7b0430d8cdb78070b4c55a'),bytes.fromhex('000102030405060708090a0b0c0d0e0f'),padded=False)
        self.assertEqual(plain.hex(),'00112233445566778899aabbccddeeff')

    def test_header_metadata_and_cover_local_only(self):
        with patch('socket.socket',side_effect=AssertionError('禁止联网')):
            info=netease.read_index(str(self.src))
            dst=self.root/'decoded.flac';netease.decode_to(str(self.src),str(dst))
        self.assertEqual(info['source'],'网易云音乐')
        self.assertEqual(info['format'],'flac')
        tags=mutagen.File(dst)
        self.assertEqual(tags['title'],['网易云合成测试'])
        self.assertEqual(tags['artist'],['测试歌手甲/测试歌手乙'])
        self.assertEqual(tags['album'],['本地测试专辑'])
        self.assertEqual(tags.pictures[0].data,self.cover)
        def pcm_md5(path):
            return subprocess.run([self.ff,'-v','error','-i',str(path),'-map','0:a:0','-f','md5','-'],capture_output=True,check=True).stdout
        self.assertEqual(pcm_md5(self.raw),pcm_md5(dst))

    def test_all_outputs_from_ncm(self):
        manifest=self.root/'list.json';manifest.write_text(json.dumps({'files':[str(self.src)]}))
        for fmt in ['mp3','flac','wav','original','both']:
            buffer=io.StringIO()
            with contextlib.redirect_stdout(buffer),patch('socket.socket',side_effect=AssertionError('禁止联网')):
                code=cli.main(['--json','--input-list',str(manifest),'-o',str(self.root/'out'/fmt),'--output-format',fmt,'-b','320k','--verify'])
            events=[json.loads(s) for s in buffer.getvalue().splitlines()]
            self.assertEqual(code,0,events)
            self.assertEqual(events[-1]['result']['files_completed'],1)
            for event in events:
                if event.get('event')=='transcode-ok':self.assertTrue(Path(event['output']).is_file())
        mp3=mutagen.File(next((self.root/'out/mp3/mp3').glob('*.mp3')))
        self.assertEqual(str(mp3.tags['TIT2']),'网易云合成测试')
        self.assertTrue(mp3.tags.getall('APIC'))

    def test_mp3_payload_and_missing_metadata(self):
        raw=self.root/'source.mp3'
        subprocess.run([self.ff,'-v','error','-i',str(self.raw),'-c:a','libmp3lame',str(raw)],check=True)
        ncm=self.root/'mp3.ncm';ncm.write_bytes(make_ncm(raw.read_bytes(),'mp3',self.cover))
        dst=self.root/'decoded.mp3';netease.decode_to(str(ncm),str(dst))
        media=mutagen.File(dst);self.assertEqual(str(media.tags['TALB']),'本地测试专辑');self.assertTrue(media.tags.getall('APIC'))
        ncm.write_bytes(make_ncm(self.raw.read_bytes(),'mp3',metadata=False))
        self.assertEqual(netease.read_index(str(ncm))['format'],'flac')

    def test_truncated_and_corrupt_files_rejected(self):
        contents=self.src.read_bytes()
        for data in [b'bad',contents[:20],contents[:40],contents[:netease.read_index(str(self.src))['offset']-1],netease.MAGIC+bytes(2)+struct.pack('<I',0xffffffff)]:
            p=self.root/'bad.ncm';p.write_bytes(data)
            with self.assertRaises(ValueError):netease.read_index(str(p))
        p=self.root/'bad.ncm';p.write_bytes(make_ncm(b'not audio','flac'))
        with self.assertRaises(ValueError):netease.read_index(str(p))
        p.write_bytes(contents[:netease.read_index(str(self.src))['offset']+64])
        manifest=self.root/'bad-list.json';manifest.write_text(json.dumps({'files':[str(p)]}))
        buffer=io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code=cli.main(['--json','--input-list',str(manifest),'-o',str(self.root/'bad-out'),'--output-format','original'])
        self.assertEqual(code,1)
        self.assertFalse(list((self.root/'bad-out').rglob('*.flac')))

    def test_stream_mask_across_chunk_boundary(self):
        mask=netease.key_mask(b'test key')
        data=bytes(range(256))*4100
        encrypted=netease.xor_audio(data,mask)
        actual=netease.xor_audio(encrypted[:123],mask)+netease.xor_audio(encrypted[123:],mask,123)
        self.assertEqual(data,actual)

if __name__=='__main__':unittest.main()
