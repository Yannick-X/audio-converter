"""Write standard PNG-backed ICNS chunks when iconutil is unavailable."""
import struct
import sys
from pathlib import Path
root, target = map(Path, sys.argv[1:])
chunks = []
for kind, name in [('icp4','16x16'),('icp5','32x32'),('icp6','32x32@2x'),('ic07','128x128'),('ic08','256x256'),('ic09','512x512'),('ic10','512x512@2x')]:
    data = (root/('icon_'+name+'.png')).read_bytes()
    chunks.append(kind.encode()+struct.pack('>I',len(data)+8)+data)
payload=b''.join(chunks)
target.write_bytes(b'icns'+struct.pack('>I',len(payload)+8)+payload)
