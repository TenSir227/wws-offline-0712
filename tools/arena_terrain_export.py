"""Build compact offline coast heights from the local 1219756 map archives."""
from __future__ import print_function

import base64
import io
import json
import os
import re
import struct
import sys
import xml.etree.ElementTree as XML
import zipfile
import zlib
from array import array


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGES = ('islands', 'ring', 'neighbors', 'ice_islands', 'sleeping_giant', 'path_warrior',
            'ridge', 'new_tierra', 'archipelago', 'solomon_islands', 'passage', 'big_race',
            'new_dawn', 'atlantic', 'north', 'honey', 'fault_line', 'prey', 'two_brothers',
            'tierra_del_fuego', 'shards', 'sea_hope', 'naval_mission', 'north_winter',
            'canada', 'okinawa', 'conquest', 'zigzag', 'estuary', 'gold_harbor')
CHUNK_SIZE = 100
CELLS = 32
CHUNK_FILE = re.compile(r'^([0-9a-f]{4})([0-9a-f]{4})o\.cdata$')


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def resources(client, name, select=None):
    package = 'spaces_'+name
    with open(os.path.join(client,'bin','1219756','idx',package+'.idx'),'rb') as stream:
        index = stream.read()
    require(index[:4]==b'ISFP','Unexpected package index '+package)
    names,count,volumes,_,names_at,files_at,_ = struct.unpack_from('<4I3Q',index,16)
    require(volumes==1,'Unexpected volume count '+package)
    table = {}
    for pos in range(16+names_at,16+names_at+32*names,32):
        length,relative,key,parent = struct.unpack_from('<4Q',index,pos)
        table[key] = index[pos+relative:pos+relative+length-1].decode('ascii'),parent
    with open(os.path.join(client,'res_packages',package+'_0001.pkg'),'rb') as stream:
        for pos in range(16+files_at,16+files_at+48*count,48):
            key,_,offset,compression,_,size,crc,length = struct.unpack_from('<3Q4IQ',index,pos)
            name,parent = table[key]
            if select is None and name!='space.settings' and not CHUNK_FILE.match(name):
                continue
            parts = [name]
            while parent in table:
                folder,parent = table[parent]
                parts.insert(0,folder)
            if select is None:
                if len(parts)!=3 or parts[0]!='spaces':
                    continue
            elif not select(parts):
                continue
            require(compression in (0,5),'Unexpected compression '+name)
            stream.seek(offset)
            raw = stream.read(size)
            if compression:
                raw = zlib.decompress(raw,-15)
            require(len(raw)==length and zlib.crc32(raw)&0xffffffff==crc,'Resource CRC mismatch '+name)
            yield '/'.join(parts[:-1]),name,raw


def paeth(left, above, corner):
    guess = left+above-corner
    a,b,c = abs(guess-left),abs(guess-above),abs(guess-corner)
    if a<=b and a<=c:
        return left
    return above if b<=c else corner


def png_rgba(raw, expected):
    require(raw[:8]==b'\x89PNG\r\n\x1a\n','Missing height PNG')
    pos,channels = 8,4
    payload = []
    while pos<len(raw):
        length,kind = struct.unpack_from('>I4s',raw,pos)
        chunk = raw[pos+8:pos+8+length]
        pos += length+12
        if kind==b'IHDR':
            require(struct.unpack('>IIBBBBB',chunk)==(expected,expected,8,6,0,0,0),'Unexpected height PNG format')
        elif kind==b'IDAT':
            payload.append(chunk)
        elif kind==b'IEND':
            break
    data = bytearray(zlib.decompress(b''.join(payload)))
    stride = expected*channels
    require(len(data)==(stride+1)*expected,'Unexpected height PNG raster size')
    last = bytearray(stride)
    rows = []
    for offset in range(0,len(data),stride+1):
        kind = data[offset]
        require(0<=kind<=4,'Invalid height PNG filter')
        row = data[offset+1:offset+stride+1]
        if kind:
            for i in range(stride):
                left = row[i-channels] if i>=channels else 0
                corner = last[i-channels] if i>=channels else 0
                if kind==1:
                    predictor = left
                elif kind==2:
                    predictor = last[i]
                elif kind==3:
                    predictor = (left+last[i])//2
                else:
                    predictor = paeth(left,last[i],corner)
                row[i] = (row[i]+predictor)&255
        rows.extend(struct.unpack('<%di'%expected,row))
        last = row
    return rows


def heights(contents):
    with zipfile.ZipFile(io.BytesIO(contents)) as archive:
        # A 128-cell source tile reaches the target grid one level earlier.
        for name in ('terrain2/heights3','terrain2/heights2'):
            with archive.open(name) as stream:
                header = stream.read(36)
                signature = struct.unpack_from('<4s4I2fI',header)
                magic,width,height,_,version,minimum,maximum,_ = signature
                require((magic,version,header[32:36])==(b'hmp\0',4,b'gnpq'),
                        'Unsupported 1219756 terrain record '+name)
                if width==height==CELLS+1:
                    if maximum<-.4:
                        return None
                    raster = stream.read()
                    break
        else:
            raise ValueError('Missing 33-by-33 1219756 terrain height record')
    samples = png_rgba(raster,width)
    require(min(samples)>=minimum*1000-3 and max(samples)<=maximum*1000+3,'Height data disagrees with native range')
    # A tenth of a world unit is adequate for the shoreline. The seabed
    # below two units cannot affect any of the offline contact queries.
    # Match the original Python 2 export on ties, including on Python 3.
    return [decimetres(sample) for sample in samples]


def decimetres(sample):
    rounded = (abs(sample)+50)//100
    return max(-20,-rounded if sample<0 else rounded)


def air_waterline(samples,cells):
    """Keep exact corners at supported torpedo depths (-1 to 0).
    Homogeneous cells far from the boundary need only their sign.
    """
    n = cells+1
    require(len(samples)==n*n,'Incorrect shoreline dimensions')
    signs = bytearray(2 if h>=0 else (1 if h>=-1000 else 0) for h in samples)
    result = array('i',(1 if h else -20000 for h in signs))
    require(result.itemsize==4,'Expected a 32-bit C int')
    for z in range(cells):
        for i in range(z*n,z*n+cells):
            j = i+n
            if signs[i]!=1 and signs[i]==signs[i+1]==signs[j]==signs[j+1]:
                continue
            for k in (i,i+1,j,j+1):
                # The -20 floor is an empirical fit to recorded shore stops.
                result[k] = max(-20000,samples[k])
    if sys.byteorder!='little':
        result.byteswap()
    raw = result.tobytes() if hasattr(result,'tobytes') else result.tostring()
    return base64.b64encode(zlib.compress(raw,6)).decode('ascii')


def air_tile(contents):
    with zipfile.ZipFile(io.BytesIO(contents)) as archive:
        raw = archive.read('terrain2/heights')
    magic,n,h,_,version,minimum,maximum,_,codec = struct.unpack_from('<4s4I2fI4s',raw)
    require((magic,h,version,codec)==(b'hmp\0',n,4,b'gnpq') and n in (133,261),
            'Unexpected full-resolution terrain header')
    if maximum<-1.01:
        return None
    values = png_rgba(raw[36:],n)
    require(min(values)>=minimum*1000-3 and max(values)<=maximum*1000+3,'Native heights out of range')
    # The full grid carries two extra border vertices on every side.
    cells = n-5
    grid = [values[j*n+i] for j in range(2,n-2) for i in range(2,n-2)]
    if max(grid)<-1000:
        return None
    return [cells,air_waterline(grid,cells)]


def signed_hex(value):
    number = int(value,16)
    return number if number<0x8000 else number-0x10000


def build(client,package,air_coast=False,air_rocks=False):
    air_coast = air_coast or air_rocks
    map_name,settings,tiles = None,None,{}
    coast = {}
    for path,name,raw in resources(client,package):
        if map_name is None:
            map_name = path
        require(path==map_name,'Multiple spaces in '+package)
        if name=='space.settings':
            settings = XML.fromstring(raw)
        else:
            x,z = map(signed_hex,CHUNK_FILE.match(name).groups())
            tiles[x,z] = heights(raw)
            if air_coast:
                tile = air_tile(raw)
                if tile is not None:
                    coast['%d,%d'%(x,z)] = tile
    require(settings is not None and tiles,'Missing terrain in '+package)
    bounds = settings.find('bounds')
    minx,minz,maxx,maxz = [int(bounds.get(k,bounds.findtext(k))) for k in ('minX','minY','maxX','maxY')]
    width,height = (maxx-minx+1)*CELLS+1,(maxz-minz+1)*CELLS+1
    flat = array('h',[-20])*(width*height)
    for (x,z),values in sorted(tiles.items()):
        if values is None or not (minx<=x<=maxx and minz<=z<=maxz):
            continue
        x,z = (x-minx)*CELLS,(z-minz)*CELLS
        for i in range(CELLS+1):
            destination,source = width*(z+i)+x,(CELLS+1)*i
            flat[destination:destination+CELLS+1] = array('h',values[source:source+CELLS+1])
    require(max(flat)>0,'No above-water land in '+package)
    if sys.byteorder!='little':
        flat.byteswap()
    binary = flat.tobytes() if hasattr(flat,'tobytes') else flat.tostring()
    row = dict(bounds=[minx*CHUNK_SIZE,minz*CHUNK_SIZE,(maxx+1)*CHUNK_SIZE,(maxz+1)*CHUNK_SIZE],
                     shape=[width,height],step=float(CHUNK_SIZE)/CELLS,
                     grid=base64.b64encode(zlib.compress(binary,9)).decode('ascii'),
                     nativeTerrainEnabled=settings.findtext('terrain/enabled','').strip()=='true')
    if air_coast:
        row['airCoast'] = coast
    if air_rocks:
        from arena_rock_export import build_rocks
        row['airRocks'] = build_rocks(client,package,map_name,resources,row['bounds'])
    return map_name,row


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',nargs='?',default=os.path.join(ROOT,'server','data','arena_terrain.json'))
    parser.add_argument('--air-coast',action='store_true',help='add full-resolution air torpedo intersections')
    parser.add_argument('--air-rocks',action='store_true',help='also trace air torpedoes against shoreline rocks (implies --air-coast)')
    args = parser.parse_args()
    client = os.path.join(ROOT,'server','client')
    maps = dict(build(client,name,args.air_coast,args.air_rocks) for name in PACKAGES)
    with open(args.output,'w') as stream:
        json.dump(dict(version=1,maps=maps),stream,separators=(',',':'),sort_keys=True)
        stream.write('\n')
    print('Exported terrain for '+', '.join(sorted(maps)))


if __name__=='__main__':
    main()
