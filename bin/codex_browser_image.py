"""Bounded PNG decoding for actual browser receipts, using only the standard library."""
import struct
import zlib

MAX_IMAGE = 2*1024*1024


def dimensions(data):
    if not isinstance(data, bytes) or len(data)>MAX_IMAGE or data[:8]!=b'\x89PNG\r\n\x1a\n':
        raise ValueError('expected bounded PNG')
    pos=8; compressed=bytearray(); header=None; ended=False
    while pos<len(data):
        if len(data)-pos<12:raise ValueError('truncated PNG')
        n=struct.unpack('!I',data[pos:pos+4])[0];kind=data[pos+4:pos+8]
        if n>MAX_IMAGE or pos+n+12>len(data):raise ValueError('invalid PNG chunk')
        chunk=data[pos+8:pos+8+n];crc=struct.unpack('!I',data[pos+8+n:pos+12+n])[0]
        if zlib.crc32(kind+chunk)&0xffffffff!=crc:raise ValueError('PNG checksum mismatch')
        if header is None:
            if kind!=b'IHDR' or n!=13:raise ValueError('missing PNG header')
            w,h,depth,color,comp,filt,interlace=struct.unpack('!IIBBBBB',chunk)
            if not (0<w<=8192 and 0<h<=8192 and w*h<=16777216):raise ValueError('PNG dimensions exceed bound')
            # Chrome emits ordinary 8-bit RGB/RGBA noninterlaced screenshots.
            if depth!=8 or color not in (2,6) or comp or filt or interlace:raise ValueError('unsupported screenshot encoding')
            header=(w,h,3 if color==2 else 4)
        elif kind==b'IHDR':raise ValueError('duplicate PNG header')
        if kind==b'IDAT':compressed.extend(chunk)
        if kind==b'IEND':
            if n or pos+12!=len(data):raise ValueError('invalid PNG end')
            ended=True;break
        pos+=n+12
    if not ended or not compressed:raise ValueError('incomplete PNG')
    w,h,channels=header;size=h*(1+w*channels);decoder=zlib.decompressobj()
    raw=decoder.decompress(bytes(compressed),size+1)
    if len(raw)!=size or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError('PNG pixels do not match dimensions')
    if any(raw[i] not in range(5) for i in range(0,size,1+w*channels)):
        raise ValueError('invalid PNG row filter')
    return w,h
