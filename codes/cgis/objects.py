'''
Map objects: points drawn by the user (a volcano, a fumarole, a borehole, a
GNSS station...), each with a symbol, a name, the coordinates and an
optional depth.

The symbols are defined once, here, as simple shapes in the box
[-1, 1] x [-1, 1] (y up): the viewer draws them as SVG and the figure
export as GMT custom symbols, so that they look the same in both.

Objects are stored in small CSV files in ``CAT/cgis_obj`` (first line
``# cgis objects``), which can be edited by hand and are loaded with
"+ Catalogue":

    # cgis objects
    name,symbol,lat,lon,depth_km,color,size,note
    Solfatara,fumarole,40.827,14.139,,#d62828,1,main vent
'''

import csv
import io
import math
import os
import os.path as op
import re
from collections import OrderedDict

from . import paths

OBJECTS_DIR = op.join(paths.CAT_DIR, 'cgis_obj')
MAGIC = '# cgis objects'
COLUMNS = ('name', 'symbol', 'lat', 'lon', 'depth_km', 'color', 'size',
           'note')
DEFAULT_SYMBOL = 'diamond'
DEFAULT_COLOR = '#d62828'
MAX_OBJECTS = 5000


class ObjectError(Exception):
    pass


# ----------------------------------------------------------------- symbols
#
# shapes: ('poly', points, fill), ('line', points), ('circle', (x, y), r,
# fill). fill: 'main' (the colour of the object), 'white', 'dark' or None.
# Outlines are always dark.


def _arc(cx, cy, r, a0, a1, n=24):
    return [[cx + r * math.cos(math.radians(a0 + (a1 - a0) * k / n)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * k / n))]
            for k in range(n + 1)]


def _star(n, r_out, r_in, rot=90.):
    pts = []
    for k in range(2 * n):
        r = r_out if k % 2 == 0 else r_in
        a = math.radians(rot + 180. * k / n)
        pts.append([r * math.cos(a), r * math.sin(a)])
    return pts


def _wave(x, y0, y1, amp, n=18):
    return [[x + amp * math.sin(2. * math.pi * 1.25 * k / n),
             y0 + (y1 - y0) * k / n] for k in range(n + 1)]


def _drop():
    # teardrop: a circle with a pointed top
    pts = [[0., 0.95]]
    pts += _arc(0., -0.3, 0.62, 60., -240., 30)
    return pts


def _symbols():
    s = OrderedDict()

    def add(key, label, shapes):
        s[key] = {'label': label, 'shapes': shapes}

    add('star', 'Main shock / epicentre',
        [('poly', _star(5, 1.0, 0.42), 'main')])
    add('target', 'Hypocentre / source',
        [('circle', (0., 0.), 0.78, 'white'),
         ('line', [[-1., 0.], [1., 0.]]), ('line', [[0., -1.], [0., 1.]]),
         ('circle', (0., 0.), 0.36, 'main')])
    add('diamond', 'Point of interest',
        [('poly', [[0., 1.], [0.72, 0.], [0., -1.], [-0.72, 0.]], 'main')])
    add('cross', 'Mark',
        [('poly', [[-0.2, 1.], [0.2, 1.], [0.2, 0.2], [1., 0.2], [1., -0.2],
                   [0.2, -0.2], [0.2, -1.], [-0.2, -1.], [-0.2, -0.2],
                   [-1., -0.2], [-1., 0.2], [-0.2, 0.2]], 'main')])
    add('flag', 'Flag',
        [('line', [[-0.55, -1.], [-0.55, 1.]]),
         ('poly', [[-0.55, 1.], [0.85, 0.55], [-0.55, 0.1]], 'main')])
    add('volcano', 'Volcano',
        [('poly', [[-1., -0.8], [-0.3, 0.2], [-0.12, 0.05], [0.12, 0.05],
                   [0.3, 0.2], [1., -0.8]], 'main'),
         ('line', [[0., 0.3], [0., 0.95]]),
         ('line', [[-0.2, 0.4], [-0.5, 0.85]]),
         ('line', [[0.2, 0.4], [0.5, 0.85]])])
    add('crater', 'Crater / vent',
        [('circle', (0., 0.), 0.95, 'main'),
         ('circle', (0., 0.), 0.5, 'white')]
        + [('line', [[0.5 * math.cos(math.radians(a)),
                      0.5 * math.sin(math.radians(a))],
                     [0.95 * math.cos(math.radians(a)),
                      0.95 * math.sin(math.radians(a))]])
           for a in range(0, 360, 45)])
    add('fumarole', 'Fumarole',
        [('poly', [[-0.95, -1.]] + _arc(0., -1., 0.95, 180., 0., 20)
          + [[0.95, -1.]], 'main'),
         ('line', _wave(-0.5, 0.05, 0.95, 0.14)),
         ('line', _wave(0., 0.15, 1.0, 0.14)),
         ('line', _wave(0.5, 0.05, 0.95, 0.14))])
    add('gas', 'Gas emission',
        [('circle', (-0.3, -0.5), 0.5, 'main'),
         ('circle', (0.45, 0.1), 0.36, 'main'),
         ('circle', (-0.1, 0.7), 0.25, 'main')])
    add('spring', 'Hot spring / water',
        [('poly', _drop(), 'main')])
    add('uplift', 'Uplift / deformation',
        [('poly', [[0., 1.], [0.8, 0.1], [0.3, 0.1], [0.3, -1.],
                   [-0.3, -1.], [-0.3, 0.1], [-0.8, 0.1]], 'main')])
    add('explosion', 'Explosion / blast',
        [('poly', _star(8, 1.0, 0.5), 'main'),
         ('circle', (0., 0.), 0.22, 'white')])
    add('well', 'Borehole / well',
        [('line', [[-1., 0.], [1., 0.]]), ('line', [[0., -1.], [0., 1.]]),
         ('circle', (0., 0.), 0.55, 'main')])
    add('station', 'Seismic station',
        [('poly', [[-0.95, 0.8], [0.95, 0.8], [0., -0.9]], 'main')])
    add('gnss', 'GNSS station',
        [('poly', [[-1., -0.75], [1., -0.75], [0., 0.95]], 'white'),
         ('circle', (0., -0.18), 0.3, 'main')])
    add('sensor', 'Sensor (tilt, strain, gas...)',
        [('poly', [[-0.8, -0.8], [0.8, -0.8], [0.8, 0.8], [-0.8, 0.8]],
          'main'),
         ('circle', (0., 0.), 0.3, 'white')])
    add('town', 'Town',
        [('circle', (0., 0.), 0.9, 'white'),
         ('circle', (0., 0.), 0.48, 'main')])
    add('building', 'Building',
        [('poly', [[-0.8, -0.9], [0.8, -0.9], [0.8, 0.05], [1., 0.05],
                   [0., 0.95], [-1., 0.05], [-0.8, 0.05]], 'main'),
         ('poly', [[-0.2, -0.9], [0.2, -0.9], [0.2, -0.3], [-0.2, -0.3]],
          'white')])
    add('plant', 'Plant (power, geothermal...)',
        [('poly', [[-1., -0.8], [1., -0.8], [1., 0.15], [0.45, -0.2],
                   [0.45, 0.15], [-0.1, -0.2], [-0.1, 0.15], [-0.4, -0.05],
                   [-0.4, 0.95], [-0.8, 0.95], [-0.8, -0.05], [-1., -0.05]],
          'main')])
    return s


SYMBOLS = _symbols()


def symbols_payload():
    '''Symbol definitions for the viewer (JSON friendly).'''
    out = OrderedDict()
    for key, d in SYMBOLS.items():
        shapes = []
        for sh in d['shapes']:
            if sh[0] == 'poly':
                shapes.append({'t': 'poly', 'f': sh[2], 'p': [
                    [round(x, 3), round(y, 3)] for (x, y) in sh[1]]})
            elif sh[0] == 'line':
                shapes.append({'t': 'line', 'p': [
                    [round(x, 3), round(y, 3)] for (x, y) in sh[1]]})
            else:
                shapes.append({'t': 'circle', 'f': sh[3], 'c': [
                    round(sh[1][0], 3), round(sh[1][1], 3)],
                    'r': round(sh[2], 3)})
        out[key] = {'label': d['label'], 'shapes': shapes}
    return out


_GMT_FILL = {'white': ' -Gwhite', 'dark': ' -G34/34/34', None: ' -G-'}


def write_gmt_symbol(key, dirname):
    '''
    Write the GMT custom symbol of ``key`` (plotted with ``-Sk<path>/size``,
    fill = colour of the object, pen = outline) and return its path without
    the ``.def`` extension.
    '''
    sym = SYMBOLS.get(key) or SYMBOLS[DEFAULT_SYMBOL]
    path = op.join(dirname, 'cgisobj_%s' % (key if key in SYMBOLS
                                           else DEFAULT_SYMBOL))
    with open(path + '.def', 'w') as f:
        f.write('# cgis object symbol: %s\n' % sym['label'])
        for sh in sym['shapes']:
            if sh[0] == 'circle':
                (cx, cy), r, fill = sh[1], sh[2], sh[3]
                f.write('%.4f %.4f %.4f c%s\n' % (
                    0.5 * cx, 0.5 * cy, r, _GMT_FILL.get(fill, '')))
                continue
            pts = list(sh[1])
            if sh[0] == 'poly':
                opt = _GMT_FILL.get(sh[2], '')
                pts = pts + [pts[0]]
            else:
                opt = ' -G-'
            for k, (x, y) in enumerate(pts):
                f.write('%.4f %.4f %s%s\n' % (
                    0.5 * x, 0.5 * y, 'M' if k == 0 else 'D',
                    opt if k == 0 else ''))
    return path


# ------------------------------------------------------------------- files


_HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


def _float(v, default=None):
    try:
        f = float(str(v).strip().replace(',', '.'))
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def clean_object(d):
    '''A valid object (plain dict) from user data, or None.'''
    if not isinstance(d, dict):
        return None
    lat = _float(d.get('lat'))
    lon = _float(d.get('lon'))
    if lat is None or lon is None or not -90. <= lat <= 90. \
            or not -360. <= lon <= 360.:
        return None
    symbol = str(d.get('symbol') or '').strip().lower()
    color = str(d.get('color') or '').strip()
    size = _float(d.get('size'), 1.)
    depth = _float(d.get('depth_km'))
    return {
        'name': str(d.get('name') or '').strip()[:200],
        'symbol': symbol if symbol in SYMBOLS else DEFAULT_SYMBOL,
        'lat': round(lat, 6),
        'lon': round((lon + 180.) % 360. - 180., 6),
        'depth_km': None if depth is None else round(depth, 4),
        'color': color.lower() if _HEX_RE.match(color) else DEFAULT_COLOR,
        'size': min(5., max(0.2, size)),
        'note': str(d.get('note') or '').strip()[:500],
    }


def clean_objects(items):
    out = []
    for d in (items or [])[:MAX_OBJECTS]:
        o = clean_object(d)
        if o is not None:
            out.append(o)
    return out


def is_objects_file(path):
    '''True for a cgis objects file (first line "# cgis objects").'''
    try:
        with open(path, 'rb') as f:
            head = f.read(256)
    except OSError:
        return False
    return head.lstrip(b'\xef\xbb\xbf \t\r\n').lower().startswith(
        MAGIC.encode('ascii'))


def load(path):
    '''Read an objects file: ``(objects, n_skipped)``.'''
    if not op.isfile(path):
        raise ObjectError('file not found: %s' % path)
    with open(path, 'rb') as f:
        raw = f.read()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('latin-1')
    lines = [ln for ln in text.splitlines()
             if ln.strip() and not ln.lstrip().startswith('#')]
    if not lines:
        return [], 0
    delim = ';' if lines[0].count(';') > lines[0].count(',') else ','
    rows = list(csv.reader(io.StringIO('\n'.join(lines)), delimiter=delim))
    header = [h.strip().lower() for h in rows[0]]
    if 'lat' not in header or 'lon' not in header:
        raise ObjectError('%s: the header needs the columns lat and lon'
                          % op.basename(path))
    objs = []
    skipped = 0
    for row in rows[1:]:
        if not any(c.strip() for c in row):
            continue
        d = {k: (row[i] if i < len(row) else '')
             for i, k in enumerate(header)}
        if 'depth' in d and 'depth_km' not in d:
            d['depth_km'] = d['depth']
        o = clean_object(d)
        if o is None:
            skipped += 1
        else:
            objs.append(o)
    return objs[:MAX_OBJECTS], skipped


_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._\- ]{0,100}$')


def save_path(name_or_path):
    '''
    Output file for ``name_or_path``: a plain name goes to ``CAT/cgis_obj``,
    a path (with a folder or ending in .csv) is used as it is.
    '''
    s = str(name_or_path or '').strip()
    if not s:
        raise ObjectError('no file name given')
    if os.sep in s or '/' in s:
        p = paths.resolve(s)
    else:
        if s.lower().endswith('.csv'):
            s = s[:-4]
        if not _NAME_RE.match(s):
            raise ObjectError('invalid name %r: use letters, digits, '
                              'spaces, . _ -' % s)
        p = op.join(OBJECTS_DIR, s)
    if not p.lower().endswith('.csv'):
        p += '.csv'
    return p


def save(path, items):
    '''Write the objects to ``path`` (atomic) and return how many.'''
    objs = clean_objects(items)
    paths.ensure_dir(op.dirname(path))
    buf = io.StringIO()
    buf.write(MAGIC + '\n')
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(COLUMNS)
    for o in objs:
        w.writerow([
            o['name'], o['symbol'], '%.6f' % o['lat'], '%.6f' % o['lon'],
            '' if o['depth_km'] is None else '%g' % o['depth_km'],
            o['color'], '%g' % o['size'], o['note']])
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(buf.getvalue())
    os.replace(tmp, path)
    return len(objs)
