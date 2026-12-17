#!/usr/bin/env python3
'''
A-posteriori correction of the VLP moment magnitude from Grond composite runs.

Why
---
Grond (composite branch) models the VLP with pyrocko's ResonatorSTF. The STF
is discretised on the time grid of the GF store (dt) into weights

    w_i = exp(-t_i / tau) * sin(2 pi f t_i),   t_i = 0, dt, ... , <= 3 tau

and, since the GF stores hold the response to a moment step, the moment
function of the source is M(t) = m0 * cumsum(w). The weights are NOT
normalised (HalfSinusoidSTF ones sum to 1), so the magnitude of m0 that
Grond reports depends on f, tau and dt: at dt = 0.05 s, sum(w) ~ 28.

Choosing a normalisation N(w) and setting w' = w / N, m0' = m0 * N leaves
every synthetic seismogram, and therefore the inversion, unchanged. Only the
magnitude is redefined:

    Mw' = Mw + 2/3 * log10(N)

Normalisations (--method)
-------------------------
    sum    N = sum(w)                         m0' = final (static) moment
    peak   N = max |cumsum(w)|                m0' = peak of the moment function
    l1     N = sum(|w|)                       m0' = total variation of M(t)
    l2     N = sqrt(tref * sum(w**2) / dt)    m0' = sqrt(tref * integral of Mdot^2)
           (--tref, default 1 s; tref = dt gives the literal sum(w'**2) = 1,
           which still depends on dt)

For the HalfSinusoidSTF of the VT, sum, peak and l1 all give N = 1.

The normalisation chosen for new runs is sum (static moment, as for the other
STFs), with the STF cut at 6 tau after a cosine taper from 5 tau (grond venv
grond_composite_mw, `stf_config: !grond.ResonatorSTFConfig {normalization:
sum, cutoff: 6, taper: 1}`).

Use this script only on catalogues of runs made with the historical STF
(`stf_type: ResonatorSTF`). Runs made with a normalised STF already report a
moment magnitude and must not be corrected. Their Mw can still differ from
the corrected old one by a few hundredths: the old STF was cut at 3 tau, and
re-running also changes the fitted tau.

Input
-----
pyrocko 'basic' event catalogues (key = value blocks separated by dashed
lines), as written by codes/read_grond_report_composite.ipynb, e.g.
CAT/catalogue_flegrei_composite_MT_LF_std_reloc_best.pf. A VLP event needs
`duration` (= tau) and a `frequency:<f>` tag. Commented-out events (#) are
corrected too and stay commented. Events without tau or f are copied
unchanged, with a warning.

Output
------
A new catalogue (default <input>_mw_<method>.pf) where magnitude, moment and
mnn..med are rescaled, and the tags `mw_norm:<method>`, `mw_grond:<old Mw>`,
`mw_deltat:<dt>` (and `mw_tref:<tref>` for l2) are appended. A catalogue that
already carries `mw_norm` is refused, so the correction cannot be applied
twice.

Examples
--------
    python codes/vlp_mw_correction.py CAT/catalogue_flegrei_composite_MT_LF_std_reloc_best.pf --method sum
    python codes/vlp_mw_correction.py CAT/catalogue_flegrei_composite_MT_LF_std_reloc_best.pf --compare
    python codes/vlp_mw_correction.py CAT/cat.pf --method l2 --tref 1.0 --store GF_STORES/campiflegrei_near_0_dist
'''

import argparse
import math
import os
import re
import sys

import numpy as np

METHODS = ('sum', 'peak', 'l1', 'l2')
SCALED_KEYS = ('moment', 'mnn', 'mee', 'mdd', 'mne', 'mnd', 'med')
DEFAULT_DELTAT = 0.05   # campiflegrei_near_0_dist, sample_rate 20 Hz

re_separator = re.compile(r'^\s*#?\s*-{5,}\s*$')
re_keyvalue = re.compile(r'^(\s*#?\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*?)\s*$')


# --- STF and normalisations -------------------------------------------------

def resonator_weights(frequency, tau, deltat):
    '''
    Weights of pyrocko's ResonatorSTF exactly as Grond uses them.

    Same floating point operations as ResonatorSTF.discretize_t(deltat, tref)
    with tref = 0 (stf_mode 'post', the composite default) and
    util.arange2(..., error='ceil') in the pyrocko of grond_composite_0.
    '''
    tmin = math.floor(0.0 / deltat) * deltat
    tmax = math.ceil(tau * 3. / deltat) * deltat
    n = int(math.ceil((tmax - tmin) / deltat)) + 1
    t = np.arange(n, dtype=float)
    t *= deltat
    t += tmin
    return t, np.exp(-t / tau) * np.sin(2.0 * np.pi * frequency * t)


def normalisation(w, method, deltat, tref=1.0):
    '''Factor N such that w / N has unit norm of the chosen kind.'''
    if method == 'sum':
        return float(np.sum(w))
    if method == 'peak':
        return float(np.max(np.abs(np.cumsum(w))))
    if method == 'l1':
        return float(np.sum(np.abs(w)))
    if method == 'l2':
        return float(np.sqrt(tref * np.sum(w**2) / deltat))
    raise ValueError('unknown method: %s' % method)


def delta_mw(frequency, tau, deltat, method, tref=1.0):
    _, w = resonator_weights(frequency, tau, deltat)
    n = normalisation(w, method, deltat, tref)
    if not n > 0.:
        raise ValueError(
            'non-positive normalisation (%g) for f=%g, tau=%g' % (n, frequency, tau))
    return n, 2. / 3. * math.log10(n)


# --- catalogue parsing ------------------------------------------------------

class Block(object):
    '''One event of a basic catalogue, kept as its original lines.'''

    def __init__(self, lines, separator):
        self.lines = lines
        self.separator = separator    # the dashed line after it, or None
        self.values = {}
        self.index = {}
        content = [ln for ln in lines if ln.strip()]
        self.commented = bool(content) and all(
            ln.lstrip().startswith('#') for ln in content)
        for i, ln in enumerate(lines):
            m = re_keyvalue.match(ln)
            if m:
                self.values[m.group(2)] = m.group(4)
                self.index[m.group(2)] = i

    @property
    def name(self):
        return self.values.get('name', '?')

    def tags(self):
        v = self.values.get('tags', '').strip()
        return [t.strip() for t in v.split(',') if t.strip()] if v else []

    def tag_value(self, key):
        for t in self.tags():
            k, _, v = t.partition(':')
            if k == key:
                return v
        return None

    def set_value(self, key, value):
        if key in self.index:
            i = self.index[key]
            m = re_keyvalue.match(self.lines[i])
            self.lines[i] = m.group(1) + key + m.group(3) + value
        else:
            prefix = '#' if self.commented else ''
            self.lines.append('%s%s = %s' % (prefix, key, value))
            self.index[key] = len(self.lines) - 1
        self.values[key] = value


def read_blocks(path):
    with open(path) as f:
        text = f.read()
    if text.lstrip().startswith(('%YAML', '--- !pf.Event')):
        raise SystemExit(
            '%s: YAML event files are not supported, only the basic '
            'catalogue format' % path)

    blocks, current = [], []
    for ln in text.splitlines():
        if re_separator.match(ln):
            blocks.append(Block(current, ln))
            current = []
        else:
            current.append(ln)
    if current:
        blocks.append(Block(current, None))
    return blocks


def write_blocks(blocks, path):
    out = []
    for b in blocks:
        out.extend(b.lines)
        if b.separator is not None:
            out.append(b.separator)
    with open(path, 'w') as f:
        f.write('\n'.join(out).rstrip('\n') + '\n')


def vlp_parameters(block):
    '''(Mw, f, tau) of a VLP event, or None with the reason.'''
    if not block.values:
        return None, None
    try:
        mw = float(block.values['magnitude'])
    except (KeyError, ValueError):
        return None, 'no magnitude'
    try:
        tau = float(block.values['duration'])
    except (KeyError, ValueError):
        return None, 'no duration (tau)'
    f = block.tag_value('frequency')
    if f is None:
        return None, 'no frequency tag'
    return (mw, float(f), tau), None


# --- main -------------------------------------------------------------------

def store_deltat(store_dir):
    with open(os.path.join(store_dir, 'config')) as f:
        for ln in f:
            m = re.match(r'^\s*sample_rate:\s*([0-9.eE+-]+)', ln)
            if m:
                return 1. / float(m.group(1))
    raise SystemExit('no sample_rate in %s/config' % store_dir)


def fmt(x):
    return '%g' % x


def compare(blocks, deltat, tref):
    print('dMw = 2/3 log10(N), dt = %g s, tref (l2) = %g s' % (deltat, tref))
    head = '%-30s %7s %6s %7s' % ('event', 'f [Hz]', 'tau[s]', 'Mw_grd')
    head += ''.join(' %7s' % ('d_' + m) for m in METHODS)
    head += ''.join(' %7s' % ('Mw_' + m) for m in METHODS)
    print(head)
    dmws = {m: [] for m in METHODS}
    for b in blocks:
        p, why = vlp_parameters(b)
        if p is None:
            continue
        mw, f, tau = p
        d = [delta_mw(f, tau, deltat, m, tref)[1] for m in METHODS]
        for m, x in zip(METHODS, d):
            dmws[m].append(x)
        name = ('#' if b.commented else '') + b.name
        print('%-30s %7.4f %6.1f %7.3f' % (name, f, tau, mw)
              + ''.join(' %7.3f' % x for x in d)
              + ''.join(' %7.3f' % (mw + x) for x in d))
    for m in METHODS:
        v = np.array(dmws[m])
        if v.size:
            print('  d_%-5s mean %.3f  std %.3f  range %.3f .. %.3f' % (
                m, v.mean(), v.std(), v.min(), v.max()))


def correct(blocks, method, deltat, tref):
    rows, skipped = [], []
    for b in blocks:
        p, why = vlp_parameters(b)
        if p is None:
            if why:
                skipped.append((b.name, why))
            continue
        mw, f, tau = p
        mw_grond = b.values['magnitude'].strip()
        n, dmw = delta_mw(f, tau, deltat, method, tref)
        mw_new = mw + dmw
        b.set_value('magnitude', fmt(mw_new))
        for k in SCALED_KEYS:
            if k in b.values:
                b.set_value(k, fmt(float(b.values[k]) * n))

        new_tags = ['mw_norm:%s' % method, 'mw_grond:%s' % mw_grond,
                    'mw_deltat:%g' % deltat]
        if method == 'l2':
            new_tags.append('mw_tref:%g' % tref)
        b.set_value('tags', ', '.join(b.tags() + new_tags))
        rows.append((('#' if b.commented else '') + b.name, f, tau, mw, n, dmw, mw_new))
    return rows, skipped


def check_moment_consistency(blocks):
    '''magnitude and moment must agree (pyrocko: Mw = log10(M0*1e7)/1.5 - 10.7).'''
    bad = []
    for b in blocks:
        try:
            mw = float(b.values['magnitude'])
            m0 = float(b.values['moment'])
        except (KeyError, ValueError):
            continue
        if abs(math.log10(m0 * 1e7) / 1.5 - 10.7 - mw) > 2e-3:
            bad.append(b.name)
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Recompute the VLP Mw of Grond composite catalogues '
                    'with a normalised ResonatorSTF.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='normalisations:' + __doc__.split(
            'Normalisations (--method)\n-------------------------')[1].split(
            'Input\n-----')[0])
    ap.add_argument('catalogues', nargs='+', help='basic-format catalogue(s)')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--method', choices=METHODS,
                   help='normalisation to apply and write')
    g.add_argument('--compare', action='store_true',
                   help='print every normalisation side by side, write nothing')
    ap.add_argument('--deltat', type=float, default=None,
                    help='GF store sampling interval [s] (default %g)'
                         % DEFAULT_DELTAT)
    ap.add_argument('--store', default=None,
                    help='GF store directory; dt is read from its config')
    ap.add_argument('--tref', type=float, default=1.0,
                    help='reference time [s] of the l2 normalisation '
                         '(default 1; tref = dt -> literal sum(w**2) = 1)')
    ap.add_argument('-o', '--output', default=None,
                    help='output file (only with a single input)')
    ap.add_argument('--dry-run', action='store_true',
                    help='print the corrections, write nothing')
    ap.add_argument('--force', action='store_true',
                    help='overwrite an existing output file')
    args = ap.parse_args(argv)

    if args.store and args.deltat:
        ap.error('give --deltat or --store, not both')
    deltat = store_deltat(args.store) if args.store else (
        args.deltat or DEFAULT_DELTAT)
    if args.output and len(args.catalogues) > 1:
        ap.error('--output needs a single input catalogue')

    for path in args.catalogues:
        blocks = read_blocks(path)
        print('\n== %s' % path)

        already = [b.name for b in blocks if b.tag_value('mw_norm') is not None]
        if already:
            sys.exit('%s: already corrected (mw_norm tag on %d events, e.g. %s); '
                     'start from the original Grond catalogue'
                     % (path, len(already), already[0]))

        if args.compare:
            compare(blocks, deltat, args.tref)
            continue

        out = args.output or '%s_mw_%s.pf' % (os.path.splitext(path)[0],
                                              args.method)
        if not args.dry_run:
            if os.path.abspath(out) == os.path.abspath(path):
                sys.exit('refusing to overwrite the input catalogue')
            if os.path.exists(out) and not args.force:
                sys.exit('%s exists (use --force to overwrite)' % out)

        rows, skipped = correct(blocks, args.method, deltat, args.tref)
        print('method %s, dt = %g s%s' % (
            args.method, deltat,
            ', tref = %g s' % args.tref if args.method == 'l2' else ''))
        print('%-30s %7s %6s %7s %9s %6s %7s' % (
            'event', 'f [Hz]', 'tau[s]', 'Mw_grd', 'N', 'dMw', 'Mw_new'))
        for r in rows:
            print('%-30s %7.4f %6.1f %7.3f %9.3f %6.3f %7.3f' % r)
        for name, why in skipped:
            print('WARNING: %s left unchanged (%s)' % (name, why))
        if not rows:
            print('nothing to correct')
            continue

        bad = check_moment_consistency(blocks)
        if bad:
            sys.exit('magnitude and moment disagree after the correction: %s'
                     % ', '.join(bad))

        if args.dry_run:
            continue

        write_blocks(blocks, out)
        print('written %s (%d events corrected, %d unchanged)' % (
            out, len(rows), len(skipped)))


if __name__ == '__main__':
    main()
