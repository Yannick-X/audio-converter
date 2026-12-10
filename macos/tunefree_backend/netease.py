"""Local NCM reader for user-authorized files.

NCM layout/key derivation adapted from Feng11z/unlock-music/src/decrypt/ncm.ts.
Copyright (c) 2019-2023 MengYX, MIT; see Licenses/UnlockMusic-MIT.txt.
Uses macOS CommonCrypto; never reads accounts, requests keys, or downloads covers.
"""
from __future__ import annotations
import base64
import ctypes
import json
import os
import struct
from pathlib import Path

MAGIC = b'CTENFDAM'
CORE_KEY = bytes.fromhex('687a4852416d736f356b496e62617857')
META_KEY = bytes.fromhex('2331346c6a6b5f215c5d2630553c2728')
MAX_SECTION = 32 * 1024 * 1024


def aes_ecb(data, key, encrypt=False, padded=True):
    """macOS system AES implementation, including strict PKCS#7 validation."""
    if len(key) != 16 or (not encrypt and (not data or len(data) % 16)):
        raise ValueError('NCM AES 密钥或数据块长度无效')
    lib = ctypes.CDLL('/usr/lib/system/libcommonCrypto.dylib')
    fn = lib.CCCrypt
    fn.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                   ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    fn.restype = ctypes.c_int32
    keybuf = ctypes.create_string_buffer(key)
    inputbuf = ctypes.create_string_buffer(data)
    output = ctypes.create_string_buffer(len(data) + 16)
    written = ctypes.c_size_t()
    status = fn(0 if encrypt else 1, 0, 2 | (1 if padded else 0),
                keybuf, len(key), None, inputbuf, len(data),
                output, len(output), ctypes.byref(written))
    if status:
        raise ValueError('NCM 密钥或元数据损坏（AES 校验失败）')
    return output.raw[:written.value]


def key_mask(key):
    if not key:
        raise ValueError('NCM 音频密钥为空')
    box = list(range(256))
    j = 0
    for i in range(256):
        j = (box[i] + j + key[i % len(key)]) & 255
        box[i], box[j] = box[j], box[i]
    mask = []
    for index in range(256):
        i = (index + 1) & 255
        a = box[i]
        b = box[(i + a) & 255]
        mask.append(box[(a + b) & 255])
    return bytes(mask)


def xor_audio(data, mask, offset=0):
    start = offset % 256
    rotated = mask[start:] + mask[:start]
    stream = (rotated * ((len(data) + 255) // 256))[:len(data)]
    return (int.from_bytes(data, 'little') ^ int.from_bytes(stream, 'little')).to_bytes(len(data), 'little')


def _exact(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise ValueError('NCM 文件已截断或数据长度无效')
    return data


def _section(stream, limit=MAX_SECTION):
    count = struct.unpack('<I', _exact(stream, 4))[0]
    if count > limit:
        raise ValueError('NCM 元数据区过大或文件已损坏')
    return _exact(stream, count)


def read_index(path):
    """Read bounded header/metadata; sniff the decoded audio instead of trusting tags."""
    size = os.path.getsize(path)
    if size > 512 * 1024 * 1024:
        raise ValueError('NCM 文件超过 512 MB，暂不支持')
    with open(path, 'rb') as stream:
        if _exact(stream, 8) != MAGIC:
            raise ValueError('NCM 文件头无效或文件已损坏')
        _exact(stream, 2)
        encrypted = bytes(v ^ 0x64 for v in _section(stream, 65536))
        key = aes_ecb(encrypted, CORE_KEY)
        if not key.startswith(b'neteasecloudmusic'):
            raise ValueError('NCM 音频密钥标记无效')
        mask = key_mask(key[17:])
        encrypted_meta = _section(stream)
        meta = {}
        if encrypted_meta:
            blob = bytes(v ^ 0x63 for v in encrypted_meta)
            if not blob.startswith(b"163 key(Don't modify):"):
                raise ValueError('NCM 元数据标记无效')
            try:
                cipher = base64.b64decode(blob[22:], validate=True)
                text = aes_ecb(cipher, META_KEY).decode('utf-8')
                label, text = text.split(':', 1)
                meta = json.loads(text)
                if label == 'dj':
                    meta = meta['mainMusic']
                if not isinstance(meta, dict):
                    raise ValueError('元数据应为对象')
            except (ValueError, KeyError, UnicodeError) as exc:
                raise ValueError('NCM 元数据损坏：%s' % exc)
        _exact(stream, 5)  # reserved CRC and gap
        cover_space, cover_size = struct.unpack('<II', _exact(stream, 8))
        if cover_size > cover_space or cover_space > MAX_SECTION:
            raise ValueError('NCM 内嵌封面长度无效')
        picture = _exact(stream, cover_space)[:cover_size]
        offset = stream.tell()
        if offset >= size:
            raise ValueError('NCM 文件没有音频数据')
        head = xor_audio(stream.read(16), mask)
    if head.startswith(b'fLaC'):
        fmt = 'flac'
    elif head.startswith(b'ID3') or (len(head) >= 2 and head[0] == 255 and head[1] & 0xE0 == 0xE0):
        fmt = 'mp3'
    else:
        raise ValueError('NCM 中没有可识别的 MP3/FLAC 音频，文件可能损坏或版本不支持')
    artists = meta.get('artist', [])
    names = [str(item[0]) for item in artists if isinstance(item, list) and item and isinstance(item[0], str)] if isinstance(artists, list) else []
    tags = {key: value for key, value in {
        'title': meta.get('musicName'), 'artist': '/'.join(names), 'album': meta.get('album')
    }.items() if isinstance(value, str) and value}
    return dict(path=path, size=size, format=fmt, kind='网易云音乐', source='网易云音乐',
                container='ncm', offset=offset, mask=mask, picture=picture, tags=tags, **tags)


def public_info(index):
    return {k: v for k, v in index.items() if k not in ('mask', 'picture', 'offset', 'tags')}


def _apply_local_tags(path, info):
    from mutagen.flac import FLAC, Picture
    from mutagen.mp3 import MP3
    from mutagen.id3 import TIT2, TPE1, TALB, APIC
    picture = info['picture']
    mime = 'image/png' if picture.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg' if picture.startswith(b'\xff\xd8') else None
    if info['format'] == 'flac':
        media = FLAC(path)
        for key, value in info['tags'].items():
            if not media.get(key): media[key] = value
        if mime and not media.pictures:
            cover = Picture(); cover.type = 3; cover.mime = mime; cover.data = picture
            media.add_picture(cover)
        media.save()
    else:
        media = MP3(path)
        if media.tags is None: media.add_tags()
        for name, frame, key in [('TIT2', TIT2, 'title'), ('TPE1', TPE1, 'artist'), ('TALB', TALB, 'album')]:
            if name not in media.tags and info['tags'].get(key):
                media.tags.add(frame(encoding=3, text=info['tags'][key]))
        if mime and not media.tags.getall('APIC'):
            media.tags.add(APIC(encoding=3, mime=mime, type=3, desc='Cover', data=picture))
        media.save()


def decode_to(path, target):
    info = read_index(path)
    with open(path, 'rb') as source, open(target, 'wb') as output:
        source.seek(info['offset'])
        offset = 0
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk: break
            output.write(xor_audio(chunk, info['mask'], offset))
            offset += len(chunk)
    _apply_local_tags(target, info)
    return public_info(info)
