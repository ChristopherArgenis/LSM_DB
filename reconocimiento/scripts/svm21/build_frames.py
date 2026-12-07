"""Convierte CM30_TSP.csv (1 fila = 1 video) en una matriz de frames: 21 KP x (x,y,z) = 63 features.
Lee línea por línea para no cargar los 280 MB en memoria. Descarta frames sin mano."""
import sys, numpy as np
from pathlib import Path
src = Path(sys.argv[1]); out = Path(sys.argv[2])
with open(src, 'rb') as f:
    header = f.readline().decode().strip().split(',')
    meta = {k: header.index(k) for k in ['input_source', 'participante', 'clase', 'total_frames']}
    pos = {c: i for i, c in enumerate(header)}
    nfr = max(int(c.split('_')[0][1:]) for c in header if c.startswith('F'))+1
    hand_idx = {h: np.array([[pos[f'F{fr}_{h}_LW_KP{k}_{a}'] for k in range(21) for a in 'xyz'] for fr in range(nfr)]) for h in ['left_hand','right_hand']}
    X, subj, cls, vid, frame, hand = [], [], [], [], [], []
    stats = []
    for v, line in enumerate(f):
        p = line.decode().rstrip('\r\n').split(',')
        arr = np.array([float(x) if x not in ('', 'nan', 'NaN') else np.nan for x in p[9:]], dtype=np.float32)
        arr = np.concatenate([np.full(9, np.nan, np.float32), arr])
        kept = {}
        for h in ['right_hand', 'left_hand']:
            m = arr[hand_idx[h]]                      # (nfr, 63)
            ok = np.isfinite(m).all(1)
            kept[h] = int(ok.sum())
            X.append(m[ok]); n = int(ok.sum())
            subj += [p[meta['participante']]]*n; cls += [p[meta['clase']]]*n
            vid += [v]*n; frame += list(np.where(ok)[0]); hand += [h]*n
        stats.append((p[0], p[meta['participante']], p[meta['clase']], int(p[meta['total_frames']]), kept['right_hand'], kept['left_hand']))
        if v % 30 == 0: print(v, p[0], kept, flush=True)
X = np.concatenate(X)
np.savez_compressed(out, X=X, subj=np.array(subj), cls=np.array(cls), vid=np.array(vid), frame=np.array(frame), hand=np.array(hand))
import csv
with open(out.with_suffix('.videos.csv'), 'w', newline='') as g:
    w = csv.writer(g); w.writerow(['video','participante','clase','total_frames','frames_right','frames_left']); w.writerows(stats)
print('X', X.shape)
