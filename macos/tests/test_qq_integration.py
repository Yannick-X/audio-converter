"""Exercise the new batch pipeline with real musicex layout and mocked official API."""
import contextlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tunefree_backend import audio,cli,ekey,qmc2,selftest
from test_ekey import FakeResponse


class QQMusicexIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        ff=audio.require_ffmpeg();raw=self.root/'raw.flac'
        subprocess.run([ff,'-v','error','-f','lavfi','-i','sine=frequency=330:duration=0.3',str(raw)],check=True)
        key=bytes((i*17+3)&255 for i in range(512));self.ek=selftest._make_ekey(key,encv2=True)
        meta=bytearray(176);struct.pack_into('<I',meta,0,123456)
        for offset,value in [(0x0c,'TEST_MEDIA_MID'),(0x48,'TEST_RESOURCE.mflac')]:
            encoded=value.encode('utf-16le');meta[offset:offset+len(encoded)]=encoded
        self.src=self.root/'qq-musicex.mflac'
        self.src.write_bytes(qmc2.make_cipher(key).decrypt(raw.read_bytes())+meta+struct.pack('<II',192,1)+b'musicex\x00')
        self.manifest=self.root/'files.json';self.manifest.write_text(json.dumps({'files':[str(self.src)]}))
        self.creds=ekey.Credentials('TEST_USER','TEST_AUTHORIZATION','synthetic fixture')
        ekey._CACHE.clear()

    def tearDown(self):
        ekey._CACHE.clear();self.temp.cleanup()

    def run_cli(self,extra=()):
        buf=io.StringIO()
        with contextlib.redirect_stdout(buf):
            code=cli.main(['--json','--input-list',str(self.manifest),'-o',str(self.root/'out'),'--output-format','mp3','--verify']+list(extra))
        return code,[json.loads(x) for x in buf.getvalue().splitlines()]

    def test_default_restores_official_authorization_and_converts(self):
        payload=json.dumps({'req_1':{'code':0,'data':{'midurlinfo':[{'result':0,'ekey':self.ek}]}}}).encode()
        with patch.object(ekey,'get_credentials',return_value=self.creds),patch('urllib.request.urlopen',return_value=FakeResponse(payload)) as network:
            code,events=self.run_cli()
        self.assertEqual(code,0,events);self.assertEqual(events[-1]['result']['files_completed'],1)
        self.assertEqual(network.call_count,1)
        req=json.loads(network.call_args.args[0].data)
        self.assertEqual(req['req_1']['param']['filename'],['TEST_RESOURCE.mflac'])
        self.assertEqual(req['req_1']['param']['songmid'],['TEST_MEDIA_MID'])
        self.assertTrue(list((self.root/'out/mp3').glob('*.mp3')))

    def test_explicit_offline_flag_still_disables_network(self):
        with patch.object(ekey,'get_credentials',return_value=self.creds),patch('urllib.request.urlopen') as network:
            code,events=self.run_cli(['--no-ekey-fetch'])
        self.assertEqual(code,1);network.assert_not_called()
        self.assertEqual(events[-1]['result']['errors'][0]['reason'],'ekey')

    def test_real_authorization_failure_is_not_hidden(self):
        failure=urllib.error.HTTPError(ekey.API_URL,502,'gateway',{},None)
        with patch.object(ekey,'get_credentials',return_value=self.creds),patch('urllib.request.urlopen',side_effect=failure):
            code,events=self.run_cli()
        self.assertEqual(code,1)
        result=events[-1]['result'];self.assertEqual(result['files_completed'],0)
        self.assertEqual(result['errors'][0]['reason'],'ekey')
        self.assertIn('HTTP 502',result['errors'][0]['message'])
        self.assertFalse(list((self.root/'out').rglob('*.mp3')))
