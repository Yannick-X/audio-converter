"""Local-only import pipeline. No account access, online key retrieval or online metadata."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import mutagen
from . import audio, decrypt
from .job import normalize_bitrate

EXTENSIONS = {'.mp3', '.flac', '.wav', '.ogg', '.m4a', '.aac', '.aiff', '.aif', '.ncm'}


def scan(root, output=None):
    if os.path.isfile(root):
        return [root]
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith('.') and
                   (not output or os.path.realpath(os.path.join(folder, d)) != os.path.realpath(output))]
        for name in names:
            if Path(name).suffix.lower() in EXTENSIONS or decrypt.is_supported(name):
                found.append(os.path.join(folder, name))
    return sorted(found)


def inspect(path):
    with open(path, 'rb') as f:
        head = f.read(16)
    if head.startswith(b'CTENFDAM') or Path(path).suffix.lower() == '.ncm':
        from . import netease
        return netease.public_info(netease.read_index(path))
    if decrypt.is_supported(path):
        row = decrypt.probe(path)
        row['source'] = 'QQ音乐'
        return row
    if head.startswith(b"fLaC"):
        from mutagen.flac import FLAC
        media = FLAC(path)
    elif head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        from mutagen.wave import WAVE
        media = WAVE(path)
    elif head.startswith(b"OggS"):
        from mutagen.oggvorbis import OggVorbis
        from mutagen.oggopus import OggOpus
        with open(path, "rb") as stream:
            prefix = stream.read(128)
        media = OggOpus(path) if b"OpusHead" in prefix else OggVorbis(path)
    else:
        media = mutagen.File(path)
    if media is None:
        raise ValueError('无法识别音频格式或文件已损坏')
    fmt = { 'FLAC': 'flac', 'MP3': 'mp3', 'WAVE': 'wav', 'OggVorbis': 'ogg',
            'OggOpus': 'ogg', 'MP4': 'm4a', 'AAC': 'aac', 'AIFF': 'aiff' }.get(type(media).__name__)
    if not fmt:
        raise ValueError('不支持的音频容器')
    text = str(media.tags or '').lower()
    source = '网易云音乐' if any(s in text for s in ('163 key', 'netease', 'music.163.com', '网易云')) else '来源未知'
    row = dict(path=path, size=os.path.getsize(path), kind=source, source=source, format=fmt)
    try:
        easy = mutagen.File(path, easy=True)
        for key in ('title', 'artist', 'album', 'date'):
            values = (easy.tags or {}).get(key, []) if easy is not None else []
            row['year' if key == 'date' else key] = '/'.join(str(v) for v in values)
    except mutagen.MutagenError:
        pass
    return row


def execute(ffmpeg, source, target, fmt, bitrate, verify, fill_tags=True):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.tunefree-', suffix=target.suffix, dir=str(target.parent))
    os.close(fd)
    try:
        if fmt == 'original':
            shutil.copyfile(source, temp)
        else:
            cmd = [ffmpeg, '-v', 'error', '-nostdin', '-y', '-i', str(source), '-map', '0:a:0']
            # Keep attached artwork where the destination container supports it.
            if fmt in ('mp3', 'flac'):
                cmd += ['-map', '0:v?', '-c:v', 'copy', '-disposition:v', 'attached_pic']
            cmd += ['-map_metadata', '0']
            if fill_tags:
                media = mutagen.File(source, easy=True)
                existing = dict(media.tags or {}) if media is not None else {}
                fallback = audio.merge_tags({}, Path(source).name)
                for key in ('title', 'artist'):
                    if not existing.get(key) and fallback.get(key):
                        cmd += ['-metadata', key + '=' + fallback[key]]
            cmd += {'mp3': ['-c:a', 'libmp3lame', '-b:a', bitrate, '-id3v2_version', '3'],
                    'flac': ['-c:a', 'flac'], 'wav': ['-c:a', 'pcm_s24le', '-write_id3v2', '1']}[fmt]
            proc = subprocess.run(cmd + [temp], capture_output=True)
            if proc.returncode:
                raise ValueError(proc.stderr.decode('utf-8', 'replace')[-1800:])
        # Decode the entire output before committing. Never publish partial outputs.
        if True:
            proc = subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-nostdin', '-i', temp,
                                   '-map', '0:a:0', '-f', 'null', '-'], capture_output=True)
            if proc.returncode:
                raise ValueError('输出解码校验失败：' + proc.stderr.decode('utf-8', 'replace')[-1000:])
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def dispatch(args, reporter, root, files, batch):
    started = time.time()
    output = os.path.abspath(os.path.expanduser(args.output or os.path.join(os.path.dirname(root) if os.path.isfile(root) else root, 'output')))
    files = files if files is not None else scan(root, output)
    if args.info:
        for src in files:
            try:
                row = inspect(src)
            except Exception as exc:
                row = dict(path=src, kind='受保护格式' if Path(src).suffix.lower() == '.ncm' else '来源未知', error=str(exc))
            reporter.file_event(dict(event='info', info=row))
        return 0 if files else 1
    result = dict(files_found=len(files), decrypted=0, decrypt_failed=0, decrypt_skipped=0,
                  mp3_ok=0, mp3_failed=0, mp3_skipped=0, files_completed=0, cancelled=False, errors=[])
    ffmpeg = args.ffmpeg or audio.require_ffmpeg()
    fmt = args.output_format
    if args.keep_flac: fmt = 'both'
    if args.no_mp3: fmt = 'original'
    # Deterministic names across retry subsets and across container types.
    names = {}
    used = set()
    for src in (batch or files):
        stem = Path(src).stem
        key = stem.casefold()
        if key in used:
            stem += ' (' + hashlib.sha256(src.encode()).hexdigest()[:10] + ')'
        used.add(stem.casefold())
        names[src] = stem
    try:
        for index, src in enumerate(files, 1):
            imported = False
            try:
                row = inspect(src)
                with tempfile.TemporaryDirectory(prefix='tunefree-plus-') as scratch:
                    source = src
                    if row.get('container') == 'ncm':
                        from . import netease
                        source = os.path.join(scratch, Path(src).stem + '.' + row['format'])
                        netease.decode_to(src, source)
                    elif decrypt.is_supported(src):
                        source = os.path.join(scratch, Path(src).stem + '.' + row['format'])
                        # Preserve the original QQ authorization path for musicex.
                        if row.get('kind') == 'musicex' and not args.ekey and not args.no_ekey_fetch:
                            reporter.log('info', 'QQ 新版文件：向 QQ音乐官方获取授权密钥，音频仍在本地处理')
                        decrypt.decrypt_file(src, source, ekey=args.ekey, overwrite=True,
                                             auto_ekey=not args.no_ekey_fetch,
                                             authst=args.authst, uin=args.uin)
                    if source == src and not decrypt.is_supported(src) and Path(src).suffix.lower() != '.' + row['format']:
                        source = os.path.join(scratch, Path(src).stem + '.' + row['format'])
                        shutil.copyfile(src, source)
                    reporter.file_event(dict(event='decrypt-ok', input=src, output=source, info=row))
                    result['decrypted'] += 1
                    imported = True
                    reporter._emit(dict(event='progress', phase='转码', done=index-1, total=len(files), percent=100*(index-1)/len(files), file=Path(src).name))
                    formats = ['original', 'mp3'] if fmt == 'both' else [fmt]
                    for selected in formats:
                        ext = row['format'] if selected == 'original' else selected
                        dst = os.path.join(output, selected, names[src] + '.' + ext)
                        if os.path.realpath(dst) == os.path.realpath(src):
                            raise ValueError('输出路径与源文件相同，已拒绝覆盖')
                        if os.path.exists(dst) and not args.force:
                            result['mp3_skipped'] += 1
                            reporter.file_event(dict(event='transcode-skip', input=source, output=dst))
                            continue
                        execute(ffmpeg, source, dst, selected, normalize_bitrate(args.bitrate), args.verify, not args.no_tags)
                        result['mp3_ok'] += 1
                        reporter.file_event(dict(event='transcode-ok', input=source, output=dst))
                    result['files_completed'] += 1
            except Exception as exc:
                stage = 'transcode' if imported else 'decrypt'
                result['mp3_failed' if imported else 'decrypt_failed'] += 1
                reason = getattr(exc, 'reason', 'local-audio')
                result['errors'].append(dict(path=src, stage=stage, reason=reason, message=str(exc)))
                reporter.file_event(dict(event=stage+'-fail', input=source if imported else src, reason=reason, message=str(exc)))
                reporter.log('error', Path(src).name + '：' + str(exc))
            reporter._emit(dict(event='progress', phase='转码', done=index, total=len(files), percent=100*index/len(files), file=Path(src).name))
    except KeyboardInterrupt:
        result['cancelled'] = True
    result['elapsed'] = time.time()-started
    reporter._emit(dict(event='result', result=result))
    return 130 if result['cancelled'] else (0 if result['mp3_ok'] or result['mp3_skipped'] else 1)
