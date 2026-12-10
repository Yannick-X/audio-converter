"""Clear synthesized Finder view coordinates from a build-local HFS+ catalog.

DiscRecording makehybrid assigns (-1, -1) to every catalog item's location.
Those FinderInfo bytes invalidate strict code-signature validation after copying.
Only catalog FinderInfo is changed; data forks, permissions, symlinks and signatures
are untouched. The image must be an unmounted, uncompressed Apple HFS+ image.
"""
import struct
import sys
from pathlib import Path


def clean(path):
    data = bytearray(Path(path).read_bytes())
    u16 = lambda offset: struct.unpack_from('>H', data, offset)[0]
    u32 = lambda offset: struct.unpack_from('>I', data, offset)[0]
    if data[:2] != b'ER' or data[512:514] != b'PM':
        raise ValueError('Expected Apple partition-map image')
    count = u32(512 + 4)
    partitions = []
    for index in range(count):
        pos = 512 * (index + 1)
        if data[pos:pos+2] != b'PM':
            raise ValueError('Invalid partition map')
        if data[pos+48:pos+80].split(b'\0')[0] == b'Apple_HFS':
            partitions.append((u32(pos+8)*512, u32(pos+12)*512))
    if len(partitions) != 1:
        raise ValueError('Expected one HFS+ partition')
    base, size = partitions[0]
    vh = base + 1024
    if data[vh:vh+2] != b'H+':
        raise ValueError('Expected HFS+ volume header')
    block_size = u32(vh+40)
    fork = vh+272
    logical_size = struct.unpack_from('>Q', data, fork)[0]
    extents = [(u32(fork+16+i*8), u32(fork+20+i*8)) for i in range(8)]
    if sum(n*block_size for _, n in extents) < logical_size:
        raise ValueError('Overflow extents are not supported')

    def physical(offset, length):
        for start, blocks in extents:
            span = blocks*block_size
            if offset < span:
                if offset + length > span:
                    raise ValueError('Catalog node crosses an extent boundary')
                pos = base + start*block_size + offset
                if not base <= pos < pos+length <= base+size <= len(data):
                    raise ValueError('Catalog range outside image')
                return pos
            offset -= span
        raise ValueError('Catalog offset outside extents')

    node_size = u16(physical(32, 2))
    if node_size not in (512,1024,2048,4096,8192,16384,32768):
        raise ValueError('Invalid B-tree node size')
    changed = 0
    for offset in range(0, logical_size-node_size+1, node_size):
        node = physical(offset, node_size)
        if data[node+8] != 255:  # leaf node
            continue
        records = u16(node+10)
        if records*2+14 >= node_size:
            raise ValueError('Invalid B-tree record count')
        for index in range(records):
            begin = u16(node+node_size-2*(index+1))
            end = u16(node+node_size-2*(index+2))
            payload = node+begin+2+u16(node+begin)
            if not node+14 <= node+begin < payload <= node+end <= node+node_size-2*(records+1):
                raise ValueError('Invalid catalog record bounds')
            if u16(payload) in (1,2):  # folder / file catalog records
                if payload+80 > node+end:
                    raise ValueError('Truncated file catalog record')
                if any(data[payload+48:payload+80]):
                    data[payload+48:payload+80] = bytes(32)
                    changed += 1
    if not changed:
        raise ValueError('No catalog FinderInfo entries found')
    Path(path).write_bytes(data)
    return changed


if __name__ == '__main__':
    print('Cleared FinderInfo on %d HFS+ catalog entries' % clean(sys.argv[1]))
