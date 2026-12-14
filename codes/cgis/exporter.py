'''
Figure export with PyGMT (PDF, SVG, PNG): map, cross-section, time plot and
P/T-axes stereonet. Colours, sizes and beachball types follow the viewer
settings sent with the request. SVG is converted from the GMT PDF with
pdftocairo (poppler).

Symbol sizes are given in screen pixels in the viewer; in the figures
1 px = PX_CM * symbol_scale cm.
'''

import math
import os
import os.path as op
import shutil
import subprocess
import tempfile
import threading
import time

import numpy as num

from pyrocko import util

from . import colormaps, geo, topography
from .stations import CLASS_COLORS, CLASS_ORDER, CLASS_LABELS
from .catalog import rotated_mt, BEACHBALL_TYPES

PX_CM = 0.02
FORMATS = ('pdf', 'svg', 'png')

_gmt_lock = threading.Lock()
_tmp_counter = [0]


class ExportError(Exception):
    pass


def _pygmt():
    '''
    Import pygmt. GMT_LIBRARY_PATH is set first: otherwise pygmt runs
    ``gmt --show-library`` at every module call (~0.5 s per call).
    '''
    if not os.environ.get('GMT_LIBRARY_PATH'):
        exe = shutil.which('gmt')
        if exe:
            try:
                lib = subprocess.run([exe, '--show-library'],
                                     capture_output=True, text=True,
                                     timeout=30).stdout.strip()
                if lib and op.isfile(lib):
                    os.environ['GMT_LIBRARY_PATH'] = op.dirname(lib)
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        import pygmt
    except Exception as e:
        raise ExportError('PyGMT not available: %s' % e)
    return pygmt


# ----------------------------------------------------------------- helpers


def _opt(d, key, default, typ=float):
    v = d.get(key, default)
    if v is None:
        return default
    try:
        v = typ(v)
    except (TypeError, ValueError):
        raise ExportError('invalid value for %s: %r' % (key, v))
    if typ is float and not math.isfinite(v):
        raise ExportError('invalid value for %s' % key)
    return v


def _out_path(req):
    path = req.get('path')
    if not path:
        raise ExportError('no output file')
    path = op.abspath(op.expanduser(str(path)))
    fmt = op.splitext(path)[1].lower().lstrip('.')
    if fmt not in FORMATS:
        raise ExportError('format .%s not supported (use pdf, svg or png)'
                          % fmt)
    os.makedirs(op.dirname(path), exist_ok=True)
    return path, fmt


_TYPOGRAPHY = {'\u2032': "'", '\u2019': "'", '\u2018': "'", '\u201c': '"',
               '\u201d': '"', '\u2013': '-', '\u2014': '-', '\u2212': '-',
               '\u2026': '...', '\u00a0': ' ', '\u2265': '>=', '\u2264': '<='}


def _gmt_text(s):
    '''Text for GMT text labels (Latin-1; typographic marks made plain).'''
    s = str(s or '')
    for k, v in _TYPOGRAPHY.items():
        s = s.replace(k, v)
    return s.encode('latin-1', 'replace').decode('latin-1')


def _gmt_label(s):
    '''
    Text for -B titles/labels: quotes and "+" (the start of a modifier)
    would break the GMT arguments, they are written as octal codes.
    '''
    return _gmt_text(s).replace('\\', '/').replace('"', '\\042').replace(
        "'", '\\047').replace('+', '\\053')


def _save(fig, path, fmt, tmp, th=None):
    # a tight crop looks cramped on a coloured page: leave a margin
    kw = dict(crop='+m0.25c') if th is not None and th.dark else {}
    if fmt == 'pdf':
        fig.savefig(path, **kw)
    elif fmt == 'png':
        fig.savefig(path, dpi=300, **kw)
    else:
        exe = shutil.which('pdftocairo')
        if exe is None:
            raise ExportError(
                'SVG export needs pdftocairo (brew install poppler)')
        pdf = op.join(tmp, 'figure.pdf')
        fig.savefig(pdf, **kw)
        p = subprocess.run([exe, '-svg', pdf, path], capture_output=True,
                           text=True)
        if p.returncode != 0:
            raise ExportError('pdftocairo failed: %s' % p.stderr.strip())
    if not op.isfile(path):
        raise ExportError('the figure was not written')


class _Theme(object):
    '''
    Colours of what is drawn around and over the data: page, frame, text,
    legend boxes, base map, section traces.
    '''

    def __init__(self, **colours):
        self.__dict__.update(colours)


LIGHT = _Theme(
    dark=False, fg='black', box='white', box_pen='gray40', halo='white',
    grid='225/225/225', land='245/245/240', shore='gray30',
    symbol_pen='34/34/34', line='black', corridor='black@90', end_font='black', end_box='white@20',
    grey_fill='190/190/190', grey_pen='150/150/150')

# dark figure: dark page and relief, light frame and text. The relief
# palette and the sea colour belong to the theme (neutral greys, as in the
# 'Dark relief' base map of the viewer).
DARK = _Theme(
    dark=True, fg='236/236/236', page='24/25/28', box='36/37/41',
    box_pen='150/150/150', halo='12/12/12', grid='70/70/70',
    land='76/76/78', shore='128/129/132', water='#232227',
    relief=((60, 60, 61), (112, 112, 113)), symbol_pen='236/236/236',
    line='245/245/245', corridor='245/245/245@94', end_font='20/20/20',
    end_box='238/238/238@8', grey_fill='100/100/100', grey_pen='70/70/70')


def _theme(opts):
    return DARK if str(opts.get('theme', 'light')) == 'dark' else LIGHT


def _config(width_cm, th=LIGHT):
    '''
    GMT settings shared by the figures and the font scale: text and legends
    shrink (down to 70 %) in figures narrower than 13 cm.
    '''
    f = min(1., max(0.7, width_cm / 13.))
    conf = dict(
        FONT_ANNOT_PRIMARY='%.1fp,Helvetica,%s' % (8. * f, th.fg),
        FONT_LABEL='%.1fp,Helvetica,%s' % (9. * f, th.fg),
        FONT_TITLE='%.1fp,Helvetica-Bold,%s' % (12. * f, th.fg),
        MAP_FRAME_TYPE='plain', MAP_FRAME_PEN='0.8p,%s' % th.fg,
        MAP_TICK_LENGTH_PRIMARY='3p', MAP_TITLE_OFFSET='6p',
        MAP_LABEL_OFFSET='5p', MAP_ANNOT_OFFSET_PRIMARY='3p',
        MAP_GRID_PEN_PRIMARY='0.25p,%s' % th.grid)
    if th.dark:
        # the page colour is painted when the first layer is drawn
        conf.update(PS_PAGE_COLOR=th.page,
                    MAP_TICK_PEN_PRIMARY='0.5p,%s' % th.fg,
                    MAP_DEFAULT_PEN='0.25p,%s' % th.fg)
    return conf, f


_year_cache = {}


def _year_start(year):
    if year not in _year_cache:
        _year_cache[year] = util.str_to_time('%04d-01-01 00:00:00' % year)
    return _year_cache[year]


def decimal_year(t):
    '''Decimal year of pyrocko (UTC) times, vectorised.'''
    t = num.atleast_1d(num.asarray(t, dtype=float))
    out = num.full(t.shape, num.nan)
    ok = num.isfinite(t)
    if not ok.any():
        return out
    y0 = int(util.time_to_str(t[ok].min(), format='%Y'))
    y1 = int(util.time_to_str(t[ok].max(), format='%Y')) + 1
    years = num.arange(y0, y1 + 1)
    starts = num.array([_year_start(int(y)) for y in years])
    i = num.clip(num.searchsorted(starts, t[ok], side='right') - 1, 0,
                 len(years) - 2)
    out[ok] = years[i] + (t[ok] - starts[i]) / (starts[i + 1] - starts[i])
    return out


_TIME_STEPS = [
    (60., 'm', 1), (300., 'm', 5), (600., 'm', 10), (1800., 'm', 30),
    (3600., 'h', 1), (7200., 'h', 2), (10800., 'h', 3), (21600., 'h', 6),
    (43200., 'h', 12), (86400., 'd', 1), (2 * 86400., 'd', 2),
    (5 * 86400., 'd', 5), (10 * 86400., 'd', 10),
    (30.44 * 86400., 'M', 1), (91.3 * 86400., 'M', 3),
    (182.6 * 86400., 'M', 6), (365.25 * 86400., 'Y', 1),
    (730.5 * 86400., 'Y', 2), (1826. * 86400., 'Y', 5),
    (3652. * 86400., 'Y', 10), (7305. * 86400., 'Y', 20),
    (18262. * 86400., 'Y', 50), (36525. * 86400., 'Y', 100)]


def time_ticks(t0, t1, nmax=7):
    '''
    Calendar ticks (UTC) between two pyrocko times: list of ``(time,
    label)`` and the unit of the step ('m', 'h', 'd', 'M' or 'Y'). Hours
    and minutes are labelled HH:MM, with the date at midnight.
    '''
    import calendar
    span = max(t1 - t0, 1.)
    step, unit, n = _TIME_STEPS[-1]
    for step, unit, n in _TIME_STEPS:
        if span / step <= nmax:
            break
    y0 = int(util.time_to_str(t0, format='%Y'))
    out = []
    if unit in ('Y', 'M'):
        y = y0 - y0 % n if unit == 'Y' else y0
        mo = 1
        while len(out) < 400:
            t = float(calendar.timegm((y, mo, 1, 0, 0, 0)))
            if t > t1:
                break
            if t >= t0:
                out.append((t, '%04d' % y if unit == 'Y' or (mo == 1 and n >= 6)
                            else '%04d-%02d' % (y, mo)))
            if unit == 'Y':
                y += n
            else:
                mo += n
                if mo > 12:
                    mo -= 12
                    y += 1
    else:
        if unit == 'd':
            # day steps restart at the first of each month
            tt = time.gmtime(t0)
            y, mo = tt.tm_year, tt.tm_mon
            while len(out) < 400:
                first = calendar.timegm((y, mo, 1, 0, 0, 0))
                ndays = calendar.monthrange(y, mo)[1]
                if first > t1:
                    break
                for d in range(0, ndays, n):
                    if n > 1 and ndays - d < 0.6 * n:
                        break       # no tick right before the next month
                    t = float(first + d * 86400)
                    if t0 <= t <= t1:
                        out.append((t, '%04d-%02d-%02d' % (y, mo, d + 1)))
                mo += 1
                if mo > 12:
                    mo, y = 1, y + 1
        else:
            t = math.ceil(t0 / step) * step
            while t <= t1 and len(out) < 400:
                tt = time.gmtime(t)
                if tt.tm_hour == 0 and tt.tm_min == 0:
                    lab = '%02d-%02d' % (tt.tm_mon, tt.tm_mday)
                else:
                    lab = '%02d:%02d' % (tt.tm_hour, tt.tm_min)
                out.append((float(t), lab))
                t += step
    return out, unit


def _time_span_label(t0, t1, unit):
    '''Axis label for a time axis with ``time_ticks`` annotations.'''
    if unit in ('m', 'h'):
        d0 = util.time_to_str(t0, format='%Y-%m-%d')
        d1 = util.time_to_str(t1, format='%Y-%m-%d')
        return 'Time (UTC), %s' % (d0 if d0 == d1 else '%s to %s' % (d0, d1))
    return 'Origin time (UTC)'


def _custom_axis(tmp, name, ticks, grid=False):
    '''GMT custom annotation file from ``(position, label)`` pairs.'''
    path = op.join(tmp, name)
    with open(path, 'w') as f:
        for pos, lab in ticks:
            f.write('%.10g %s %s\n' % (pos, 'ag' if grid else 'a', lab))
    return path


def _datetimes(t):
    '''pyrocko (UTC) times -> numpy datetime64[ms] (timezone free).'''
    return num.round(num.asarray(t, dtype=float) * 1000.).astype(
        'int64').astype('datetime64[ms]')


def _iso(t):
    return util.time_to_str(t, format='%Y-%m-%dT%H:%M:%S.3FRAC')


class Style:
    '''Viewer style: colour mapping, symbol sizes, beachballs.'''

    def __init__(self, d):
        d = d or {}
        self.color_by = d.get('color_by', 'depth')
        if self.color_by not in ('depth', 'time'):
            raise ExportError('invalid color_by: %s' % self.color_by)
        self.cmap = d.get('cmap') or (colormaps.DEFAULT_DEPTH_CMAP
                                      if self.color_by == 'depth'
                                      else colormaps.DEFAULT_TIME_CMAP)
        self.cmap = colormaps.CMAP_ALIASES.get(self.cmap, self.cmap)
        if self.cmap not in colormaps.CMAPS:     # e.g. from an old session
            self.cmap = colormaps.DEFAULT_DEPTH_CMAP \
                if self.color_by == 'depth' else colormaps.DEFAULT_TIME_CMAP
        self.reverse = bool(d.get('reverse', False))
        self.vmin = _opt(d, 'vmin', 0.)
        self.vmax = _opt(d, 'vmax', 1.)
        s = d.get('size') or {}
        self.base = _opt(s, 'base', 4.)
        self.growth = _opt(s, 'growth', 1.8)
        self.ref = _opt(s, 'ref', 1.)
        self.nomag = _opt(s, 'nomag', 4.)
        self.rmin = _opt(s, 'min', 1.5)
        self.rmax = _opt(s, 'max', 60.)
        self.bb_type = d.get('bb_type', 'deviatoric')
        if self.bb_type not in BEACHBALL_TYPES:
            raise ExportError('invalid beachball type: %s' % self.bb_type)
        self.bb_scale = _opt(d, 'bb_scale', 1.6)
        self.symbol_scale = _opt(d, 'symbol_scale', 1.)
        # optional colouring (faulting style, %CLVD, %ISO, tag): the
        # colours come per event from the viewer, with legend information
        self.attr = d.get('attr') or None

    def radius_px(self, mag):
        mag = num.asarray(mag, dtype=float)
        r = num.full(mag.shape, self.nomag)
        ok = num.isfinite(mag)
        r[ok] = num.clip(self.base * self.growth ** (mag[ok] - self.ref),
                         self.rmin, self.rmax)
        return r

    def diameter_cm(self, mag, layer_scale=1.):
        return 2. * self.radius_px(mag) * layer_scale * PX_CM \
            * self.symbol_scale

    def values(self, cat, idx):
        '''Colour values in CPT units (depth km or decimal year).'''
        if self.color_by == 'depth':
            return cat.depth_km[idx]
        if getattr(cat, 'no_time', False):
            return num.full(len(idx), num.nan)
        return decimal_year(cat.time[idx])

    def cpt_range(self):
        if self.color_by == 'depth':
            return self.vmin, self.vmax
        a, b = decimal_year([self.vmin, self.vmax])
        return a, b

    def label(self):
        return 'Depth (km)' if self.color_by == 'depth' \
            else 'Origin time (year)'

    def write_cpt(self, tmp):
        path = op.join(tmp, 'events.cpt')
        vmin, vmax = self.cpt_range()
        colormaps.write_cpt(path, self.cmap, vmin, vmax, self.reverse)
        return path


class Layer:
    '''One catalogue as requested for export.'''

    def __init__(self, app, d):
        self.cat = app.catalog(d.get('id'))
        n = len(self.cat.events)

        def idx(key):
            a = num.array(sorted(set(int(i) for i in d.get(key) or [])),
                          dtype=int)
            return a[(a >= 0) & (a < n)]

        self.idx = idx('indices')
        self.grey = num.setdiff1d(idx('grey'), self.idx)
        color = d.get('color')
        self.color = colormaps.hex_color(colormaps.parse_hex(color)) \
            if color else None
        self.opacity = min(1., max(0.05, _opt(d, 'opacity', 0.85)))
        self.size_scale = max(0.05, _opt(d, 'size_scale', 1.))
        self.beachballs = bool(d.get('beachballs', True)) \
            and self.cat.has_mt
        self.name = d.get('name') or self.cat.name
        self.explicit = None
        cols = d.get('colors')
        if cols is not None:
            raw = [int(i) for i in d.get('indices') or []]
            if len(cols) != len(raw):
                raise ExportError('colours and indices do not match')
            self.explicit = {
                i: colormaps.hex_color(colormaps.parse_hex(c))
                for (i, c) in zip(raw, cols)}

    @property
    def transparency(self):
        return int(round((1. - self.opacity) * 100.))


def _layers(app, req):
    return [Layer(app, d) for d in req.get('layers', [])]


def _m6_use(mt):
    '''Normalised moment tensor in GMT order (mrr mtt mff mrt mrf mtf).'''
    m6 = num.array(mt.m6_up_south_east(), dtype=float)
    norm = num.max(num.abs(m6))
    return m6 / norm if norm > 0 else m6


def _fill(layer, style, idx, cpt, tmp):
    '''Colour values and CPT for the events ``idx`` of an auto layer.'''
    if layer.explicit is None:
        return style.values(layer.cat, idx), cpt
    hexes = [layer.explicit.get(int(i), '#a0a0a0') for i in idx]
    uniq = sorted(set(hexes))
    code = {h: k for (k, h) in enumerate(uniq)}
    _tmp_counter[0] += 1
    path = op.join(tmp, 'categorical_%d.cpt' % _tmp_counter[0])
    with open(path, 'w') as f:
        for h, k in code.items():
            rgb = '%d/%d/%d' % colormaps.parse_hex(h)
            f.write('%g %s %g %s\n' % (k - 0.5, rgb, k + 0.5, rgb))
    return num.array([code[h] for h in hexes], dtype=float), path


def _plot_events(fig, layer, style, x, y, idx, cpt, tmp, mts=None,
                 grey=False, th=LIGHT):
    """
    Draw events ``idx`` of a layer at plot coordinates (x, y): circles, and
    beachballs for MT events when enabled (``mts`` maps event index to the
    moment tensor to draw, rotated for sections). Largest symbols are drawn
    first so that small events stay visible.
    """
    pygmt = _pygmt()
    if len(idx) == 0:
        return
    cat = layer.cat
    diam = style.diameter_cm(cat.mag[idx], layer.size_scale)

    if grey:
        order = num.argsort(-diam)
        fig.plot(x=x[order], y=y[order], style='c', size=diam[order] * 0.7,
                 fill=th.grey_fill, pen='0.15p,%s' % th.grey_pen,
                 transparency=40)
        return

    is_bb = num.zeros(len(idx), dtype=bool)
    if layer.beachballs and mts is not None:
        is_bb = num.array([int(i) in mts for i in idx], dtype=bool)

    circ = ~is_bb
    if circ.any():
        order = num.nonzero(circ)[0][num.argsort(-diam[circ])]
        kwargs = dict(x=x[order], y=y[order], style='c', size=diam[order],
                      pen='0.25p,40/40/40')
        if layer.transparency > 0:
            kwargs['transparency'] = layer.transparency
        if layer.color:
            kwargs['fill'] = layer.color
        else:
            kwargs['fill'], kwargs['cmap'] = _fill(layer, style, idx[order],
                                                   cpt, tmp)
        fig.plot(**kwargs)

    if is_bb.any():
        sel = num.nonzero(is_bb)[0]
        bdiam = num.maximum(diam[sel] * style.bb_scale, 0.05)
        vals, bb_cpt = _fill(layer, style, idx[sel], cpt, tmp)
        order = num.argsort(-bdiam)
        _tmp_counter[0] += 1
        fn = op.join(tmp, 'meca_%d.txt' % _tmp_counter[0])
        with open(fn, 'w') as f:
            for j in order:
                k = sel[j]
                mt = mts[int(idx[k])]
                v = vals[j] if math.isfinite(vals[j]) else 0.
                if style.bb_type == 'dc':
                    st, dp, rk = mt.both_strike_dip_rake()[0]
                    cols = (st, dp, rk, 5.)
                else:
                    cols = tuple(_m6_use(mt)) + (23,)
                f.write(' '.join('%.10g' % c for c in
                                 (x[k], y[k], v) + cols + (bdiam[j],))
                        + '\n')
        # no numeric scale: GMT reads the size (cm) from the last column
        kwargs = dict(spec=fn, scale='+m', extensionfill='white',
                      pen='0.35p,30/30/30')
        if style.bb_type == 'dc':
            kwargs['convention'] = 'aki'
        else:
            kwargs['convention'] = 'mt'
            kwargs['component'] = style.bb_type
        if layer.color:
            kwargs['compressionfill'] = layer.color
        else:
            kwargs['cmap'] = bb_cpt
        if layer.transparency > 0:
            kwargs['transparency'] = layer.transparency
        with pygmt.config(PROJ_LENGTH_UNIT='c'):
            fig.meca(**kwargs)


def _any_auto(layers):
    return any(la.color is None and len(la.idx) > 0 for la in layers)


def _ref_mags(layers):
    """Up to 4 integer magnitudes spanning the plotted range."""
    mags = num.concatenate([la.cat.mag[la.idx] for la in layers]
                           + [num.zeros(0)])
    mags = mags[num.isfinite(mags)]
    if mags.size == 0:
        return []
    lo = int(math.ceil(mags.min()))
    hi = int(math.floor(mags.max()))
    if hi < lo:
        return [float(round(float(mags.mean()), 1))]
    vals = list(range(lo, hi + 1))
    step = int(math.ceil(len(vals) / 4.))
    vals = vals[::-1][::step][::-1]       # always keep the largest
    return [float(v) for v in vals]


def _mag_legend(fig, layers, style, tmp, position, horizontal=False,
                max_width=None, fscale=1., th=LIGHT):
    """Magnitude legend with the same symbol sizes as the plot."""
    mags = _ref_mags(layers)
    if not mags:
        return
    scale = max((la.size_scale for la in layers if len(la.idx)),
                default=1.)
    diam = style.diameter_cm(num.array(mags), scale)
    dmax = float(diam.max())
    row = 0.3 * fscale      # approximate height of a text row (cm)
    if horizontal and max_width is not None \
            and (dmax + 0.75) * len(mags) + 0.1 > max_width:
        horizontal = False
    spec = op.join(tmp, 'maglegend_%d.txt' % id(layers))
    with open(spec, 'w') as f:
        f.write('H %.1fp,Helvetica-Bold,%s Magnitude\n' % (8. * fscale, th.fg))
        if horizontal:
            gap = max(0., dmax - row) / 2.
            f.write('G %.3fc\n' % gap)
            f.write('N %d\n' % len(mags))
            for m, d in zip(mags, diam):
                f.write('S %.3fc c %.3fc 200/200/200 0.25p,40/40/40 '
                        '%.3fc %g\n' % (dmax / 2. + 0.05, d, dmax + 0.2, m))
            f.write('G %.3fc\n' % gap)
            width = (dmax + 0.2 + 0.55 * fscale) * len(mags) + 0.1
        else:
            for m, d in zip(mags, diam):
                gap = max(0., d - row) / 2.
                f.write('G %.3fc\n' % gap)
                f.write('S %.3fc c %.3fc 200/200/200 0.25p,40/40/40 '
                        '%.3fc %g\n' % (dmax / 2. + 0.05, d, dmax + 0.25, m))
                f.write('G %.3fc\n' % gap)
            width = dmax + 0.3 + 0.7 * fscale
    fig.legend(spec=spec,
               position=position + '+w%.2fc' % max(width, 1.8 * fscale),
               box=_legend_box(th))


def _legend_box(th, transparency=15):
    return '+g%s%s+p0.4p,%s+c0.1c' % (
        th.box, '@%d' % transparency if transparency else '', th.box_pen)


def _colorbar(fig, style, cpt, position, tmp=None, fscale=1., max_width=None,
              th=LIGHT):
    '''
    Colour key below the plot: colour bar for depth/time (or %CLVD/%ISO),
    legend for categorical colours (faulting style, tags).
    '''
    attr = style.attr
    if not attr:
        if style.color_by == 'time' and tmp:
            # calendar ticks: decimal years say little over days or weeks
            ticks, unit = time_ticks(style.vmin, style.vmax, 5)
            if ticks:
                pos = decimal_year([t for (t, _) in ticks])
                axis = _custom_axis(tmp, 'cbar_time.txt',
                                    zip(pos, [lab for (_, lab) in ticks]))
                fig.colorbar(cmap=cpt, position=position, frame=[
                    'xc%s+l%s' % (axis, _time_span_label(
                        style.vmin, style.vmax, unit))])
                return
        fig.colorbar(cmap=cpt, position=position,
                     frame=['xaf+l%s' % style.label()])
        return
    label = _gmt_label(attr.get('label') or '')
    cats = attr.get('categories')
    if cats and tmp:
        cats = cats[:12]
        spec = op.join(tmp, 'catlegend.txt')
        colw = 3.2 * fscale
        ncol = min(4, len(cats) + 1)
        if max_width:
            ncol = max(1, min(ncol, int(max_width / colw)))
        sym = 'S %.2fc c %.2fc %%s 0.25p,40/40/40 %.2fc %%s\n' % (
            0.2 * fscale, 0.25 * fscale, 0.45 * fscale)
        with open(spec, 'w') as f:
            f.write('H %.1fp,Helvetica-Bold,%s %s\n'
                    % (8. * fscale, th.fg, label))
            f.write('N %d\n' % ncol)
            for c in cats:
                f.write(sym % (
                    colormaps.hex_color(colormaps.parse_hex(c.get('color'))),
                    _gmt_text(c.get('label'))))
            f.write(sym % ('160/160/160', 'other'))
        # same anchor, justification and offset as the colour bar (the
        # offset keeps the box clear of the axis annotations)
        parts = position.split('+')
        just = next((p for p in parts[1:] if p.startswith('j')), 'jTC')
        off = next((p for p in parts[1:] if p.startswith('o')), 'o0c/0.9c')
        pos = '%s+%s+w%gc+%s' % (parts[0], just, ncol * colw, off)
        fig.legend(spec=spec, position=pos, box=_legend_box(th, 0))
        return
    rng = attr.get('range')
    if rng and tmp:
        path = op.join(tmp, 'attr.cpt')
        colormaps.write_cpt(path, style.cmap, float(rng[0]), float(rng[1]),
                            style.reverse)
        fig.colorbar(cmap=path, position=position,
                     frame=['xaf+l%s' % label])


def _station_xy(app, req):
    out = []
    for d in req.get('stations', []):
        ss = app.station_set(d.get('id'))
        out.append((ss, bool(d.get('labels', False))))
    return out


def _station_items(sets, xy):
    """
    Station symbols to draw: ``xy(station)`` returns plot coordinates
    (x, y) or None to skip the station.
    """
    items = []
    for ss, labels in sets:
        for st in ss.stations:
            p = xy(st)
            if p is None:
                continue
            x, y = p
            if math.isfinite(x) and math.isfinite(y):
                items.append((x, y, st['cls'],
                              _gmt_text(st['sta']) if labels else None))
    return items


def _plot_stations(fig, items, size_cm=0.32, no_clip=False, fscale=1.,
                   th=LIGHT):
    if not items:
        return
    xs = num.array([it[0] for it in items], dtype=float)
    ys = num.array([it[1] for it in items], dtype=float)
    cls = num.array([it[2] for it in items])
    for c in CLASS_ORDER:
        sel = cls == c
        if sel.any():
            fig.plot(x=xs[sel], y=ys[sel], style='t%.2fc' % size_cm,
                     fill=CLASS_COLORS[c], pen='0.5p,black', no_clip=no_clip)
    lab = [i for i, it in enumerate(items) if it[3]]
    if lab:
        # halo: readable over symbols and relief
        fig.text(x=xs[lab], y=ys[lab], text=[items[i][3] for i in lab],
                 font='%.1fp,Helvetica-Bold,%s=~1p,%s' % (
                     6. * fscale, th.fg, th.halo),
                 justify='CB', offset='0c/%.2fc' % (size_cm * 0.65),
                 no_clip=no_clip)


def _section_station_items(sets, lat1, lon1, lat2, lon2, wkm, length, yfunc):
    items = []
    for ss, labels in sets:
        if not ss.stations:
            continue
        s_, d_, _, _ = geo.project(lat1, lon1, lat2, lon2,
                                   [st['lat'] for st in ss.stations],
                                   [st['lon'] for st in ss.stations])
        for st, si, di in zip(ss.stations, s_, d_):
            if abs(di) <= 0.5 * wkm and 0. <= si <= length:
                items.append((float(si), float(yfunc(st, si)), st['cls'],
                              _gmt_text(st['sta']) if labels else None))
    return items


def _station_legend_entries(sets):
    classes = []
    for ss, _ in sets:
        for s in ss.stations:
            if s['cls'] not in classes:
                classes.append(s['cls'])
    return [c for c in CLASS_ORDER if c in classes]


def _station_legend(fig, sets, tmp, position, fscale=1., th=LIGHT):
    classes = _station_legend_entries(sets)
    if not classes:
        return
    spec = op.join(tmp, 'stalegend.txt')
    with open(spec, 'w') as f:
        f.write('H %.1fp,Helvetica-Bold,%s Stations\n' % (8. * fscale, th.fg))
        for c in classes:
            f.write('S %.2fc t %.2fc %s 0.5p,black %.2fc %s\n'
                    % (0.2 * fscale, 0.28 * fscale, CLASS_COLORS[c],
                       0.5 * fscale, CLASS_LABELS[c]))
    if th.dark:
        # GMT ignores the header colour when it sizes the legend itself
        width = max(len(CLASS_LABELS[c]) for c in classes)
        position += '+w%.2fc' % ((0.95 + 0.14 * width) * fscale)
    fig.legend(spec=spec, position=position, box=_legend_box(th))


# ------------------------------------------------------------------ objects


def _objects(req):
    '''Map objects sent with the request (see objects.py).'''
    from . import objects as mapobj
    out = []
    for d in req.get('objects') or []:
        o = mapobj.clean_object(d)
        if o is not None:
            o['label'] = bool(d.get('label', True))
            out.append(o)
    return out


def _object_size_cm(o, style):
    # 22 px box in the viewer at size 1
    return 22. * PX_CM * style.symbol_scale * o['size']


def _plot_objects(fig, items, style, tmp, fscale=1., no_clip=False,
                  th=LIGHT):
    """Draw the objects ``(x, y, object)`` with their names."""
    from . import objects as mapobj
    for x, y, o in items:
        sym = mapobj.write_gmt_symbol(o['symbol'], tmp)
        fig.plot(x=[x], y=[y],
                 style='k%s/%.3fc' % (sym, _object_size_cm(o, style)),
                 fill=o['color'], pen='0.5p,%s' % th.symbol_pen,
                 no_clip=no_clip)
    for x, y, o in items:
        if o.get('label') and o['name']:
            fig.text(x=x, y=y, text=_gmt_text(o['name']),
                     font='%.1fp,Helvetica-Bold,%s=~1p,%s'
                     % (6.5 * fscale, th.fg, th.halo), justify='LM',
                     offset='%.2fc/0c' % (0.5 * _object_size_cm(o, style)
                                          + 0.06), no_clip=no_clip)


def _object_legend(fig, objs, tmp, position, fscale=1., th=LIGHT):
    """One entry per kind of object, in order of appearance."""
    from . import objects as mapobj
    kinds = []
    for o in objs:
        if o['symbol'] not in [k['symbol'] for k in kinds]:
            kinds.append(o)
    if not kinds:
        return
    spec = op.join(tmp, 'objlegend.txt')
    width = 0.
    with open(spec, 'w') as f:
        f.write('H %.1fp,Helvetica-Bold,%s Objects\n' % (8. * fscale, th.fg))
        for o in kinds:
            label = mapobj.SYMBOLS[o['symbol']]['label']
            width = max(width, len(label))
            f.write('S %.2fc k%s %.2fc %s 0.4p,%s %.2fc %s\n' % (
                0.22 * fscale, mapobj.write_gmt_symbol(o['symbol'], tmp),
                0.3 * fscale, o['color'], th.symbol_pen, 0.55 * fscale,
                label))
    fig.legend(spec=spec,
               position=position + '+w%.2fc' % ((0.9 + 0.135 * width)
                                                * fscale),
               box=_legend_box(th))


# -------------------------------------------------------------- topography


_RELIEF_RES = [('01s', 1), ('03s', 3), ('15s', 15), ('30s', 30), ('01m', 60),
               ('02m', 120), ('03m', 180), ('05m', 300), ('10m', 600),
               ('15m', 900), ('30m', 1800), ('01d', 3600)]


def _relief_resolution(span_deg, max_cells):
    target = span_deg * 3600. / max_cells
    ok = [name for name, sec in _RELIEF_RES if sec <= target]
    return ok[-1] if ok else _RELIEF_RES[0][0]


def _coast_resolution(span_deg):
    return 'f' if span_deg < 3 else ('h' if span_deg < 10 else
                                      ('i' if span_deg < 40 else 'l'))


def _upsample(grid, max_cells, max_factor=8.):
    '''
    Cubic resampling of a coarse DEM to the output resolution, so that the
    hillshading is computed on a smooth surface (no 90 m blocks).
    '''
    import xarray as xr
    from scipy import ndimage

    z = num.asarray(grid.values, dtype=float)
    ny, nx = z.shape
    factor = min(max_factor, max_cells / float(max(nx, ny)))
    if factor < 1.5 or nx < 4 or ny < 4:
        return grid
    lon = num.asarray(grid.coords[grid.dims[1]].values, dtype=float)
    lat = num.asarray(grid.coords[grid.dims[0]].values, dtype=float)
    nan = ~num.isfinite(z)
    zf = num.where(nan, 0., z)
    nnx = int(round((nx - 1) * factor)) + 1
    nny = int(round((ny - 1) * factor)) + 1
    zz = ndimage.zoom(zf, (nny / ny, nnx / nx), order=3, mode='nearest')
    if nan.any():
        mask = ndimage.zoom(nan.astype(num.uint8), (nny / ny, nnx / nx),
                            order=0, mode='nearest').astype(bool)
        zz[mask] = num.nan
    nny, nnx = zz.shape
    return xr.DataArray(
        zz.astype(num.float32),
        coords={'lat': num.linspace(lat[0], lat[-1], nny),
                'lon': num.linspace(lon[0], lon[-1], nnx)},
        dims=['lat', 'lon'])


def _sea_to_nan(z, sea):
    '''
    Sea cells -> NaN (painted with the water colour), except a one-cell band
    along the coast kept at 0 m. The exact coastline is then drawn by the
    GSHHG water fill: the band avoids water-coloured DEM steps on land, the
    NaN sea hides the hairline joints between the GSHHG polygons.
    '''
    from scipy import ndimage
    z = num.array(z, dtype=float)
    deep = ndimage.binary_erosion(sea, iterations=1, border_value=1)
    z[sea & ~deep] = 0.
    z[deep] = num.nan
    return z


def _draw_topography(fig, region, projection, width_cm, opts, tmp,
                     th=LIGHT):
    pygmt = _pygmt()
    import xarray as xr

    source = opts.get('topo', 'pyrocko')
    water = colormaps.hex_color(colormaps.parse_hex(
        th.water if th.dark else opts.get('water', '#a8b4bc'),
        (168, 180, 188)))
    bathy = bool(opts.get('bathymetry', False))
    span = max(region[1] - region[0], region[3] - region[2])
    cres = _coast_resolution(span)

    if source == 'none':
        try:
            fig.coast(land=th.land, water=water,
                      shorelines='0.4p,%s' % th.shore, resolution=cres)
        except Exception:
            pass
        return None

    pad_x = 0.03 * (region[1] - region[0])
    pad_y = 0.03 * (region[3] - region[2])
    padded = [region[0] - pad_x, region[1] + pad_x,
              region[2] - pad_y, region[3] + pad_y]
    max_cells = int(min(4000, max(300, width_cm / 2.54 * 300)))

    if source == 'pyrocko':
        xs, ys, z, name = topography.grid(padded, max_cells=max_cells,
                                          bathymetry=bathy)
        if not bathy:
            z = _sea_to_nan(z, ~num.isfinite(z))
        grid = xr.DataArray(z.astype(num.float32),
                            coords={'lat': ys, 'lon': xs},
                            dims=['lat', 'lon'])
    elif source == 'gmt':
        res = _relief_resolution(span, max_cells)
        try:
            grid = pygmt.datasets.load_earth_relief(
                resolution=res, region=padded, registration='gridline')
        except Exception as e:
            raise ExportError('cannot download GMT earth_relief_%s: %s'
                              % (res, e))
        if not bathy:
            zg = num.asarray(grid.values, dtype=float)
            grid = grid.copy(data=_sea_to_nan(zg, ~(zg > 0.)).astype(
                num.float32))
        name = 'GMT earth_relief_%s' % res
    else:
        raise ExportError('unknown topography source: %s' % source)

    grid = _upsample(grid, max_cells)
    zvals = num.asarray(grid.values, dtype=float)
    zmax = topography.nice_max(zvals)
    zmin = float(num.nanmin(zvals)) if bathy and num.isfinite(
        zvals).any() else None
    cpt = op.join(tmp, 'topo.cpt')
    colormaps.write_topo_cpt(
        cpt, th.relief if th.dark else opts.get('palette', 'gray'), zmax,
        colormaps.parse_hex(water), zmin)
    conf = dict(COLOR_NAN='%d/%d/%d' % colormaps.parse_hex(water))
    shading = '+a315+ne0.6'
    if th.dark:
        # GMT shades towards these values: by default the shadows of a dark
        # surface would get lighter and the lit slopes white
        conf.update(COLOR_HSV_MIN_V=0.02, COLOR_HSV_MAX_V=0.6,
                    COLOR_HSV_MIN_S=0., COLOR_HSV_MAX_S=0.)
        shading = '+a315+ne0.55'
        if bathy:
            # weaker shading below sea level: the sea stays darker than
            # the land
            shading = pygmt.grdgradient(grid=grid, azimuth=315,
                                        normalize='e0.55')
            shading = shading.where(zvals >= 0., shading * 0.35)
    with pygmt.config(**conf):
        fig.grdimage(grid=grid, cmap=cpt, shading=shading,
                     region=region, projection=projection, dpi=300)
    try:
        if not bathy:
            fig.coast(water=water, resolution=cres)
        fig.coast(shorelines='0.4p,%s' % th.shore, resolution=cres)
    except Exception:
        pass
    return name


# --------------------------------------------------------------------- map


def _map_width_km(region):
    lat = 0.5 * (region[2] + region[3])
    from pyrocko import orthodrome as od
    return od.distance_accurate50m(lat, region[0], lat, region[1]) / 1000.


def export_map(app, req):
    pygmt = _pygmt()

    path, fmt = _out_path(req)
    opts = req.get('options') or {}
    try:
        w, e, s, n = [float(x) for x in req['region']]
    except (KeyError, TypeError, ValueError):
        raise ExportError('invalid area')
    if not (e > w and n > s and -90. <= s and n <= 90.
            and e - w <= 360.):
        raise ExportError('invalid area: lon %g/%g lat %g/%g'
                          % (w, e, s, n))
    region = [w, e, s, n]
    width = min(60., max(4., _opt(opts, 'width_cm', 16.)))
    style = Style(req.get('style'))
    layers = _layers(app, req)
    sta_sets = _station_xy(app, req) if opts.get('stations', True) else []
    objs = _objects(req) if opts.get('objects', True) else []
    # legends beside the map: on request, or when the map is small
    legends = opts.get('legends', 'auto')
    outside = legends == 'outside' or (legends != 'inside' and width < 10.)
    th = _theme(opts)
    conf, fs = _config(width, th)

    with _gmt_lock, tempfile.TemporaryDirectory(prefix='cgis_') as tmp:
        fig = pygmt.Figure()
        projection = 'M%gc' % width
        title = _gmt_label(opts.get('title', ''))
        frame = ['WSne' + ('+t"%s"' % title if title else ''), 'af']
        with pygmt.config(FORMAT_GEO_MAP='ddd.xxF', **conf):
            fig.basemap(region=region, projection=projection, frame=frame)
            _draw_topography(fig, region, projection, width, opts, tmp,
                             th)

            # cross-section traces
            for sec in (req.get('sections') or []):
                try:
                    la1, lo1 = float(sec['lat1']), float(sec['lon1'])
                    la2, lo2 = float(sec['lat2']), float(sec['lon2'])
                    wkm = float(sec.get('width_km', 0.))
                except (KeyError, TypeError, ValueError):
                    raise ExportError('invalid section in request')
                if wkm > 0 and opts.get('corridors', True):
                    plats, plons = geo.corridor_polygon(la1, lo1, la2, lo2,
                                                        wkm)
                    fig.plot(x=plons, y=plats, pen='0.6p,%s,-' % th.line,
                             fill=th.corridor)
                fig.plot(x=[lo1, lo2], y=[la1, la2], pen='1.3p,%s' % th.line)
                lab = _gmt_text(sec.get('label', ''))
                fig.text(x=[lo1, lo2], y=[la1, la2],
                         text=[lab, lab + "'"],
                         font='%.1fp,Helvetica-Bold,%s' % (9. * fs,
                                                           th.end_font),
                         justify='CM', fill=th.end_box,
                         clearance='0.05c/0.05c')

            cpt = style.write_cpt(tmp)
            for la in layers:
                cat = la.cat
                if len(la.grey):
                    _plot_events(fig, la, style, cat.lon[la.grey],
                                 cat.lat[la.grey], la.grey, cpt, tmp,
                                 grey=True, th=th)
            for la in layers:
                cat = la.cat
                mts = {i: cat.mts[cat.mt_index[i]] for i in la.idx
                       if cat.mt_index[i] >= 0} if la.beachballs else None
                _plot_events(fig, la, style, cat.lon[la.idx],
                             cat.lat[la.idx], la.idx, cpt, tmp, mts=mts)

            _plot_stations(fig, _station_items(
                sta_sets, lambda st: (st['lon'], st['lat'])), fscale=fs,
                th=th)
            _plot_objects(fig, [(o['lon'], o['lat'], o) for o in objs],
                          style, tmp, fs, th=th)

            if opts.get('scalebar', True):
                wkm_map = _map_width_km(region)
                km = geo.nice_floor(wkm_map / 4.)
                # the bar with intermediate labels needs room for them
                fancy = km / wkm_map * width >= 2.6 * fs
                fig.basemap(map_scale='jBL+w%gk+o0.4c/%s+u' % (
                    km, '0.4c+f' if fancy else '0.55c'),
                    box='+g%s@25+p0.3p,%s+c0.1c' % (th.box, th.box_pen))

            # legends for what is inside the figure only
            inside = []
            for la in layers:
                lo = la.cat.lon[la.idx]
                la_ = la.cat.lat[la.idx]
                m = (lo >= w) & (lo <= e) & (la_ >= s) & (la_ <= n)
                inside.append(_Sub(la, la.idx[m]))
            objs_in = [o for o in objs
                       if w <= o['lon'] <= e and s <= o['lat'] <= n]
            if opts.get('mag_legend', True):
                _mag_legend(fig, inside, style, tmp,
                            'JTR+jTL+o0.3c/0c' if outside
                            else 'jTR+jTR+o0.2c', fscale=fs, th=th)
            if sta_sets and opts.get('station_legend', True):
                _station_legend(fig, sta_sets, tmp,
                                'JBR+jBL+o0.3c/0c' if outside
                                else 'jTL+jTL+o0.2c', fscale=fs, th=th)
            if objs_in and opts.get('object_legend', True):
                _object_legend(fig, objs_in, tmp,
                               'JMR+jML+o0.3c/0c' if outside
                               else 'jBR+jBR+o0.2c', fscale=fs, th=th)

            fig.basemap(frame=frame)

            if opts.get('colorbar', True) and _any_auto(inside):
                _colorbar(fig, style, cpt, 'JBC+w%gc/%gc+o0c/%gc+h' % (
                    0.5 * width, 0.25 * fs, 0.3 + 0.6 * fs), tmp,
                    fscale=fs, max_width=width, th=th)

        _save(fig, path, fmt, tmp, th)
    return {'path': path}


# ----------------------------------------------------------------- section


def _max_diameter_cm(sel, style):
    """Largest event symbol among ``(layer, indices, beachballs)``."""
    dmax = 0.
    for la, ii, bb in sel:
        if len(ii):
            d = float(style.diameter_cm(la.cat.mag[ii], la.size_scale).max())
            dmax = max(dmax, d * (style.bb_scale if bb else 1.))
    return dmax


def export_section(app, req):
    pygmt = _pygmt()

    path, fmt = _out_path(req)
    opts = req.get('options') or {}
    sec = req.get('section') or {}
    try:
        lat1, lon1 = float(sec['lat1']), float(sec['lon1'])
        lat2, lon2 = float(sec['lat2']), float(sec['lon2'])
        wkm = float(sec['width_km'])
    except (KeyError, TypeError, ValueError):
        raise ExportError('invalid section definition')
    if not wkm > 0:
        raise ExportError('the section width must be positive')
    label = _gmt_text(sec.get('label', 'A'))
    length, azimuth = geo.section_frame(lat1, lon1, lat2, lon2)

    style = Style(req.get('style'))
    layers = _layers(app, req)
    sta_sets = _station_xy(app, req) if opts.get('stations', True) else []
    objs = _objects(req) if opts.get('objects', True) else []
    show_bb = bool(opts.get('beachballs', True))

    # events inside the corridor
    sel = []
    for la in layers:
        cat = la.cat
        s, d, _, _ = geo.project(lat1, lon1, lat2, lon2, cat.lat, cat.lon)
        inside = (num.abs(d) <= 0.5 * wkm) & (s >= 0.) & (s <= length)
        ii = la.idx[inside[la.idx]]
        gg = la.grey[inside[la.grey]]
        sel.append((la, s, ii, gg))
    subs = [_Sub(la, ii) for (la, _, ii, _) in sel]

    # objects inside the corridor: in the section when they have a depth,
    # at the surface otherwise
    obj_deep, obj_surf = [], []
    if objs:
        so, do, _, _ = geo.project(lat1, lon1, lat2, lon2,
                                   [o['lat'] for o in objs],
                                   [o['lon'] for o in objs])
        for o, si, di in zip(objs, so, do):
            if abs(di) <= 0.5 * wkm and 0. <= si <= length:
                (obj_surf if o['depth_km'] is None else obj_deep).append(
                    (float(si), o))

    depths = num.concatenate(
        [la.cat.depth_km[ii] for (la, _, ii, _) in sel]
        + [num.array([o['depth_km'] for (_, o) in obj_deep], dtype=float)])
    depths = depths[num.isfinite(depths)]
    zmin_o = opts.get('depth_min')
    zmax_o = opts.get('depth_max')
    if depths.size:
        pad = max(0.1, 0.05 * (depths.max() - depths.min()))
        auto_min = min(0., depths.min() - pad)
        auto_max = depths.max() + pad
    else:
        auto_min, auto_max = 0., 10.
    zmin = auto_min if zmin_o is None else float(zmin_o)
    zmax = auto_max if zmax_o is None else float(zmax_o)
    if not zmax > zmin:
        raise ExportError('depth: max must be larger than min')

    width = min(60., max(4., _opt(opts, 'width_cm', 16.)))
    conf, fs = _config(width)
    true_scale = bool(opts.get('true_scale', False))

    def panel_height():
        if true_scale:
            return width * (zmax - zmin) / length
        return min(60., max(2., _opt(opts, 'height_cm', 8.)))

    # room for the largest symbol at the automatic depth limits
    dmax = _max_diameter_cm([(la, ii, la.beachballs and show_bb)
                             for (la, _, ii, _) in sel], style)
    extra = 0.5 * dmax * (zmax - zmin) / max(panel_height(), 0.5)
    if zmax_o is None:
        zmax += extra
    if zmin_o is None and zmin < 0.:
        zmin -= extra
    height = panel_height()
    if true_scale:
        if height > 60.:
            raise ExportError(
                'at true scale the section would be %.0f cm high: reduce '
                'the depth range or turn off true scale'
                % height)
        height = max(height, 1.5)

    show_topo = bool(opts.get('topo', True))
    topo_h = min(10., max(0.8, _opt(opts, 'topo_height_cm', 2.2)))
    title = _gmt_label(opts.get('title', ''))

    prof = None
    if show_topo:
        try:
            ps, pe, _ = topography.profile(
                lat1, lon1, lat2, lon2, n=600,
                bathymetry=bool(opts.get('bathymetry', False)))
            if num.isfinite(pe).any():
                prof = (ps, num.nan_to_num(pe, nan=0.))
        except topography.TopoError:
            prof = None

    ends_font = '%.1fp,Helvetica-Bold,black' % (11. * fs)

    with _gmt_lock, tempfile.TemporaryDirectory(prefix='cgis_') as tmp:
        fig = pygmt.Figure()
        cpt = style.write_cpt(tmp)
        with pygmt.config(**conf):

            proj = 'X%gc/-%gc' % (width, height)
            fig.basemap(region=[0, length, zmin, zmax], projection=proj,
                        frame=['WSne' + ('+t"%s"' % title
                                         if title and prof is None else ''),
                               'xaf+lDistance along profile (km)',
                               'yafg+lDepth (km)'])
            if zmin < 0. < zmax:
                fig.plot(x=[0, length], y=[0, 0], pen='0.4p,gray50,-')

            for (la, s, ii, gg) in sel:
                if len(gg):
                    _plot_events(fig, la, style, s[gg],
                                 la.cat.depth_km[gg], gg, cpt, tmp,
                                 grey=True)
            for (la, s, ii, gg) in sel:
                cat = la.cat
                mts = {i: rotated_mt(cat.mts[cat.mt_index[i]], azimuth)
                       for i in ii if cat.mt_index[i] >= 0} \
                    if la.beachballs and show_bb else None
                y = cat.depth_km[ii]
                ok = num.isfinite(y)
                _plot_events(fig, la, style, s[ii][ok], y[ok], ii[ok], cpt,
                             tmp, mts=mts)
            _plot_objects(fig, [(si, o['depth_km'], o) for (si, o) in obj_deep
                                if zmin <= o['depth_km'] <= zmax],
                          style, tmp, fs)

            # stations and surface objects without a topography panel: at
            # the top of the frame
            if prof is None:
                if sta_sets:
                    _plot_stations(fig, _section_station_items(
                        sta_sets, lat1, lon1, lat2, lon2, wkm, length,
                        lambda st, si: zmin), size_cm=0.3, no_clip=True,
                        fscale=fs)
                _plot_objects(fig, [(si, zmin, o) for (si, o) in obj_surf],
                              style, tmp, fs, no_clip=True)

            fig.basemap(frame=['WSne', 'xaf', 'yaf'])

            if opts.get('colorbar', True) and _any_auto(subs):
                _colorbar(fig, style, cpt, 'JBL+jTL+w%gc/%gc+o0.2c/%gc+h' % (
                    0.42 * width, 0.25 * fs, 0.7 + 0.65 * fs), tmp,
                    fscale=fs, max_width=width)
            if opts.get('mag_legend', True):
                _mag_legend(fig, subs, style, tmp,
                            'JBR+jTR+o0c/%gc' % (0.55 + 0.6 * fs),
                            horizontal=True, max_width=0.5 * width,
                            fscale=fs)

            # topography panel on top
            if prof is not None:
                ps, pe = prof
                sta_items = None
                if sta_sets:
                    def elev(st, si, ps=ps, pe=pe):
                        if st['elev'] is not None:
                            return st['elev']
                        return float(num.interp(si, ps, pe))
                    sta_items = _section_station_items(
                        sta_sets, lat1, lon1, lat2, lon2, wkm, length, elev)
                surf = [(si, float(num.interp(si, ps, pe)), o)
                        for (si, o) in obj_surf]
                tops = [it[1] for it in (sta_items or [])] \
                    + [it[1] for it in surf]
                emax = max([10., float(pe.max())] + tops)
                emin = min(0., float(pe.min()))
                span = emax - emin
                # head room for the symbols (and their names) on the profile
                emax += (0.45 if tops else 0.15) * span
                emin -= 0.05 * span
                fig.shift_origin(yshift='%gc' % (height + 0.25))
                fig.basemap(region=[0, length, emin, emax],
                            projection='X%gc/%gc' % (width, topo_h),
                            frame=['Wsne' + ('+t"%s"' % title
                                             if title else ''),
                                   'xaf', 'ya+lElev. (m)'])
                poly_x = num.concatenate([[0.], ps, [length]])
                poly_y = num.concatenate([[emin], pe, [emin]])
                fig.plot(x=poly_x, y=poly_y, fill='215/215/210',
                         pen='0.8p,40/40/40', close=True)
                if emin < 0.:
                    fig.plot(x=[0, length], y=[0, 0], pen='0.4p,90/120/160')
                if sta_items:
                    _plot_stations(fig, sta_items, size_cm=0.3, fscale=fs)
                _plot_objects(fig, surf, style, tmp, fs)
                ends_y, ends_off = emax, '0c/0.15c'
            else:
                ends_y, ends_off = zmin, '0c/0.25c'
            # the end labels stay within the width of the panel
            fig.text(x=0, y=ends_y, text=label, font=ends_font,
                     justify='LB', offset=ends_off, no_clip=True)
            fig.text(x=length, y=ends_y, text=label + "'", font=ends_font,
                     justify='RB', offset=ends_off, no_clip=True)

            if opts.get('inset', True):
                # back to the bottom of the section panel, then right
                fig.shift_origin(
                    xshift='%gc' % (width + 0.6),
                    yshift='%gc' % (-(height + 0.25) if prof is not None
                                    else 0.))
                _section_inset(fig, layers, lat1, lon1, lat2, lon2, wkm,
                               label, opts, min(5., max(3., 0.32 * width)),
                               fs)

        _save(fig, path, fmt, tmp)
    return {'path': path,
            'n': int(sum(len(ii) for (_, _, ii, _) in sel))}


class _Sub:
    '''A layer restricted to a subset of its events (for legends).'''

    def __init__(self, layer, idx):
        self.cat = layer.cat
        self.idx = idx
        self.size_scale = layer.size_scale
        self.color = layer.color


def _section_inset(fig, layers, lat1, lon1, lat2, lon2, wkm, label, opts,
                   iw=5., fscale=1.):
    plats, plons = geo.corridor_polygon(lat1, lon1, lat2, lon2, wkm)
    lo0, lo1 = float(plons.min()), float(plons.max())
    la0, la1 = float(plats.min()), float(plats.max())
    pad = 0.35 * max(lo1 - lo0, la1 - la0, 0.01)
    region = [lo0 - pad, lo1 + pad, max(-89., la0 - pad),
              min(89., la1 + pad)]
    # annotations on the right: the left side faces the section
    fig.basemap(region=region, projection='M%gc' % iw,
                frame=['wSnE', 'af'])
    span = max(region[1] - region[0], region[3] - region[2])
    water = colormaps.hex_color(colormaps.parse_hex(
        opts.get('water', '#a8b4bc'), (168, 180, 188)))
    try:
        fig.coast(land='240/240/235', water=water,
                  shorelines='0.3p,gray40',
                  resolution=_coast_resolution(span))
    except Exception:
        pass
    for la in layers:
        if len(la.idx):
            fig.plot(x=la.cat.lon[la.idx], y=la.cat.lat[la.idx],
                     style='c0.05c', fill='90/90/90')
    fig.plot(x=plons, y=plats, pen='0.6p,black,-', fill='black@85')
    fig.plot(x=[lon1, lon2], y=[lat1, lat2], pen='1.2p,red')
    fig.text(x=[lon1, lon2], y=[lat1, lat2], text=[label, label + "'"],
             font='%.1fp,Helvetica-Bold,black' % (8. * fscale),
             justify='CM', fill='white@20', clearance='0.04c/0.04c')


# --------------------------------------------------------------- time plot


def export_timeplot(app, req):
    pygmt = _pygmt()

    path, fmt = _out_path(req)
    opts = req.get('options') or {}
    ykind = opts.get('y', 'depth')
    if ykind not in ('depth', 'mag'):
        raise ExportError('invalid y variable: %s' % ykind)
    style = Style(req.get('style'))
    layers = [la for la in _layers(app, req)
              if not getattr(la.cat, 'no_time', False)]

    def yvals(cat, idx):
        return cat.depth_km[idx] if ykind == 'depth' else cat.mag[idx]

    both = [num.concatenate([la.idx, la.grey]) for la in layers]
    allt = num.concatenate([la.cat.time[ii] for la, ii in zip(layers, both)]
                           + [num.zeros(0)])
    ally = num.concatenate([yvals(la.cat, ii) for la, ii in zip(layers, both)]
                           + [num.zeros(0)])
    ok = num.isfinite(ally) & num.isfinite(allt)
    if not ok.any():
        raise ExportError('no events with %s to draw' % (
            'depth' if ykind == 'depth' else 'magnitude'))

    width = min(60., max(4., _opt(opts, 'width_cm', 18.)))
    height = min(40., max(2., _opt(opts, 'height_cm', 7.)))
    conf, fs = _config(width)
    title = _gmt_label(opts.get('title', ''))
    ylabel = 'Depth (km)' if ykind == 'depth' else 'Magnitude'
    style.symbol_scale *= _opt(opts, 'size_factor', 0.6)
    dmax = _max_diameter_cm([(la, la.idx, False) for la in layers], style)

    t0_o = opts.get('t0')
    t1_o = opts.get('t1')
    t0 = float(allt[ok].min()) if t0_o is None else float(t0_o)
    t1 = float(allt[ok].max()) if t1_o is None else float(t1_o)
    if not t1 > t0:                 # one event: a day around it
        t0, t1 = t0 - 43200., t0 + 43200.
    # margins: 2 % and, at the automatic limits, the largest symbol
    span = t1 - t0
    side = 0.5 * dmax * span / width
    t0 -= 0.02 * span + (side if t0_o is None else 0.)
    t1 += 0.02 * span + (side if t1_o is None else 0.)

    y0_o = opts.get('y0')
    y1_o = opts.get('y1')
    ymin, ymax = float(ally[ok].min()), float(ally[ok].max())
    pad = max(0.1, 0.05 * (ymax - ymin))
    y0 = ymin - pad if y0_o is None else float(y0_o)
    y1 = ymax + pad if y1_o is None else float(y1_o)
    if y0 > y1:
        y0, y1 = y1, y0
    if not y1 > y0:
        y1 = y0 + 1.
    # room for the largest symbol at the automatic limits
    extra = 0.5 * dmax * (y1 - y0) / height
    if y0_o is None:
        y0 -= extra
    if y1_o is None:
        y1 += extra

    # the time axis is linear in days from t0, with calendar ticks of ours:
    # dates and hours stay readable from decades down to minutes
    def xday(t):
        return (num.asarray(t, dtype=float) - t0) / 86400.

    ticks, unit = time_ticks(t0, t1, max(3, int(width / 2.4)))
    if len(ticks) < 2:
        ticks = [(t0 + f * (t1 - t0), util.time_to_str(
            t0 + f * (t1 - t0), format='%H:%M:%S')) for f in (0.1, 0.5, 0.9)]
        unit = 'm'
    n_shown = int(sum(num.isfinite(yvals(la.cat, la.idx)).sum()
                      for la in layers))

    with _gmt_lock, tempfile.TemporaryDirectory(prefix='cgis_') as tmp:
        fig = pygmt.Figure()
        cpt = style.write_cpt(tmp)
        pos = [(float(xday(t)), lab) for (t, lab) in ticks]
        axis_grid = _custom_axis(tmp, 'time_grid.txt', pos, grid=True)
        axis = _custom_axis(tmp, 'time_axis.txt', pos)
        with pygmt.config(**conf):
            proj = 'X%gc/%s%gc' % (width, '-' if ykind == 'depth' else '',
                                   height)
            fig.basemap(region=[0., float(xday(t1)), y0, y1],
                        projection=proj,
                        frame=['WSne' + ('+t"%s"' % title if title else ''),
                               'xc%s+l%s' % (axis_grid, _time_span_label(
                                   t0, t1, unit)),
                               'yafg+l%s' % ylabel])
            win = opts.get('window')
            if win and len(win) == 2:
                w0, w1 = xday(float(win[0])), xday(float(win[1]))
                fig.plot(x=[w0, w1, w1, w0], y=[y0, y0, y1, y1],
                         fill='255/215/120@55', close=True)
            for la in layers:
                if len(la.grey):
                    yv = yvals(la.cat, la.grey)
                    m = num.isfinite(yv)
                    _plot_events(fig, la, style,
                                 xday(la.cat.time[la.grey][m]), yv[m],
                                 la.grey[m], cpt, tmp, grey=True)
            for la in layers:
                yv = yvals(la.cat, la.idx)
                m = num.isfinite(yv)
                _plot_events(fig, la, style, xday(la.cat.time[la.idx][m]),
                             yv[m], la.idx[m], cpt, tmp, mts=None)
            fig.basemap(frame=['WSne', 'xc%s' % axis, 'yaf'])
            fig.text(position='TR', text='N = %d' % n_shown, justify='BR',
                     offset='0c/0.1c', no_clip=True,
                     font='%.1fp,Helvetica,black' % (7. * fs))

            # colours on the left, sizes on the right
            show_mag = ykind == 'depth' and opts.get('mag_legend', True)
            if opts.get('colorbar', True) and _any_auto(layers):
                _colorbar(fig, style, cpt, '%s+w%gc/%gc+o%s/%gc+h' % (
                    'JBL+jTL' if show_mag else 'JBC', 0.42 * width,
                    0.25 * fs, '0.2c' if show_mag else '0c',
                    0.7 + 0.65 * fs), tmp, fscale=fs, max_width=width)
            if show_mag:
                _mag_legend(fig, layers, style, tmp,
                            'JBR+jTR+o0c/%gc' % (0.55 + 0.6 * fs),
                            horizontal=True, max_width=0.5 * width,
                            fscale=fs)
        _save(fig, path, fmt, tmp)
    return {'path': path}


# --------------------------------------------------------------- stereonet


def equal_area_xy(trend_deg, plunge_deg):
    '''Lower-hemisphere equal-area (Schmidt) projection, unit radius.'''
    tr = num.radians(num.asarray(trend_deg, dtype=float))
    pl = num.radians(num.asarray(plunge_deg, dtype=float))
    r = num.sqrt(2.) * num.sin((num.pi / 2. - pl) / 2.)
    return r * num.sin(tr), r * num.cos(tr)


def mean_axis(trend_deg, plunge_deg):
    '''Principal direction of the orientation tensor of axial data.'''
    tr = num.radians(num.asarray(trend_deg, dtype=float))
    pl = num.radians(num.asarray(plunge_deg, dtype=float))
    ok = num.isfinite(tr) & num.isfinite(pl)
    if ok.sum() == 0:
        return None
    v = num.vstack([num.cos(pl[ok]) * num.cos(tr[ok]),
                    num.cos(pl[ok]) * num.sin(tr[ok]),
                    num.sin(pl[ok])])
    t = num.dot(v, v.T) / ok.sum()
    w, e = num.linalg.eigh(t)
    a = e[:, -1]
    if a[2] < 0:
        a = -a
    trend = math.degrees(math.atan2(a[1], a[0])) % 360.
    plunge = math.degrees(math.asin(min(1., max(-1., a[2]))))
    return trend, plunge


def export_stereonet(app, req):
    pygmt = _pygmt()
    from .catalog import mt_info

    path, fmt = _out_path(req)
    opts = req.get('options') or {}
    style = Style(req.get('style'))
    layers = _layers(app, req)
    show = [a for a in opts.get('axes', ['p', 't']) if a in ('p', 't', 'b')]
    if not show:
        raise ExportError('no axis selected')
    fixed = opts.get('color_mode', 'auto') == 'fixed'

    data = {a: {'tr': [], 'pl': [], 'val': []} for a in show}
    n_mt = 0
    for la in layers:
        cat = la.cat
        for i in la.idx:
            k = cat.mt_index[i]
            if k < 0:
                continue
            n_mt += 1
            inf = mt_info(cat.mts[k])
            if la.color:
                val = la.color
            elif la.explicit is not None:
                val = la.explicit.get(int(i), '#a0a0a0')
            else:
                v = style.values(cat, num.array([i]))
                lo, hi = style.cpt_range()
                val = colormaps.hex_color(colormaps.map_values(
                    v, lo, hi, style.cmap, style.reverse)[0])
            for a in show:
                tr = inf.get(a + '_tr')
                pl = inf.get(a + '_pl')
                if tr is not None and pl is not None:
                    data[a]['tr'].append(tr)
                    data[a]['pl'].append(pl)
                    data[a]['val'].append(val)
    if n_mt == 0:
        raise ExportError('no moment tensors among the selected events')

    width = min(30., max(4., _opt(opts, 'width_cm', 10.)))
    title = _gmt_label(opts.get('title', ''))
    symbols = {'p': 'c', 't': 't', 'b': 's'}
    fixed_col = {'p': '#2b6cb0', 't': '#d62828', 'b': '#7a7a7a'}
    names = {'p': 'P axis', 't': 'T axis', 'b': 'B (null) axis'}
    size = 0.25 * width / 10.

    with _gmt_lock, tempfile.TemporaryDirectory(prefix='cgis_') as tmp:
        fig = pygmt.Figure()
        cpt = style.write_cpt(tmp)
        R = 1.08
        conf, fs = _config(width * 1.3)
        with pygmt.config(**dict(conf, MAP_TITLE_OFFSET='4p')):
            fig.basemap(region=[-R, R, -R, R],
                        projection='X%gc/%gc' % (width, width),
                        frame=['+n' + ('+t"%s"' % title if title else '')])
            phi = num.linspace(0., 2. * num.pi, 361)
            if opts.get('net', True):
                for pl in (30., 60.):
                    r = num.sqrt(2.) * num.sin(math.radians(90. - pl) / 2.)
                    fig.plot(x=r * num.sin(phi), y=r * num.cos(phi),
                             pen='0.3p,170/170/170,-')
                for az in range(0, 180, 30):
                    a = math.radians(az)
                    fig.plot(x=[-math.sin(a), math.sin(a)],
                             y=[-math.cos(a), math.cos(a)],
                             pen='0.3p,190/190/190')
            fig.plot(x=num.sin(phi), y=num.cos(phi), pen='1p,black')
            for (tx, ty, txt, just, off) in (
                    (0., 1., 'N', 'CB', '0c/0.12c'),
                    (1., 0., 'E', 'LM', '0.12c/0c'),
                    (0., -1., 'S', 'CT', '0c/-0.12c'),
                    (-1., 0., 'W', 'RM', '-0.12c/0c')):
                fig.text(x=tx, y=ty, text=txt, font='9p,Helvetica-Bold',
                         justify=just, offset=off, no_clip=True)
            for a in show:
                d = data[a]
                if not d['tr']:
                    continue
                x, y = equal_area_xy(d['tr'], d['pl'])
                kw = dict(x=x, y=y, style='%s%.2fc' % (symbols[a], size),
                          pen='0.4p,black')
                if fixed:
                    kw['fill'] = fixed_col[a]
                else:
                    uniq = sorted(set(d['val']))
                    code = {h: k for (k, h) in enumerate(uniq)}
                    ccpt = op.join(tmp, 'pt_%s.cpt' % a)
                    with open(ccpt, 'w') as f:
                        for h, k in code.items():
                            rgb = '%d/%d/%d' % colormaps.parse_hex(h)
                            f.write('%g %s %g %s\n' % (k - .5, rgb, k + .5, rgb))
                    kw['fill'] = num.array([code[h] for h in d['val']],
                                           dtype=float)
                    kw['cmap'] = ccpt
                fig.plot(**kw)
            if opts.get('mean', True):
                for a in show:
                    d = data[a]
                    m = mean_axis(d['tr'], d['pl']) if d['tr'] else None
                    if m is None:
                        continue
                    x, y = equal_area_xy([m[0]], [m[1]])
                    fig.plot(x=x, y=y, style='a%.2fc' % (size * 2.),
                             fill=fixed_col[a], pen='0.8p,black')
                    fig.text(x=x, y=y, text=['%s %03.0f/%02.0f' % (
                        a.upper(), m[0], m[1])], font='7p,Helvetica,black',
                        justify='LM', offset='%.2fc/0c' % (size * 1.4),
                        fill='white@30')
            spec = op.join(tmp, 'legend.txt')
            with open(spec, 'w') as f:
                for a in show:
                    f.write('S 0.2c %s 0.22c %s 0.4p,black 0.45c %s\n' % (
                        symbols[a], fixed_col[a] if fixed else '200/200/200',
                        names[a]))
                f.write('L 7p,Helvetica L N = %d\n' % n_mt)
            fig.legend(spec=spec, position='jBL+jBL+o-0.1c/-0.3c',
                       box='+gwhite@20+p0.3p,gray50')
            if not fixed and opts.get('colorbar', True):
                _colorbar(fig, style, cpt,
                          'JBC+w%gc/0.22c+o0c/0.5c+h' % (0.6 * width), tmp)
        _save(fig, path, fmt, tmp)
    return {'path': path, 'n': n_mt}
