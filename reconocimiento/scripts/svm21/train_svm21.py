"""SVM con 21 keypoints (63 features: x,y,z) sobre CM30 — evaluación LOGO por participante.

Uso:
  python train_svm21.py --frames-per-video 30 --n-jobs 2 [--fix-z4] [--folds 4] [--final]

- Entrenamiento: se muestrean N frames uniformes por video (como los modelos "Baseline=30" del zip).
- Prueba: TODOS los frames con mano del participante excluido (nivel frame) y
  voto mayoritario por video (nivel video / glosa).
- Hiperparámetros iguales a Scripts/train_svm_frames.py: poly, C=4.5, degree=4, coef0=1.1, balanced.
"""
import argparse, json, time
from pathlib import Path
import numpy as np, pandas as pd, joblib
from joblib import Parallel, delayed
from sklearn.svm import SVC
from sklearn.metrics import (accuracy_score, f1_score, precision_score, recall_score,
                             matthews_corrcoef, confusion_matrix)

HERE = Path(__file__).parent
ap = argparse.ArgumentParser()
ap.add_argument('--frames-per-video', type=int, default=30)
ap.add_argument('--n-jobs', type=int, default=2)
ap.add_argument('--fix-z4', action='store_true', help='invierte el eje z del participante 4 (está espejado)')
ap.add_argument('--folds', type=str, default='all', help='"all" o lista de participantes, p.ej. 1,4')
ap.add_argument('--final', action='store_true', help='entrena además el modelo final con los 10 participantes')
args = ap.parse_args()

d = np.load(HERE / 'frames21.npz')
X, subj, cls, vid = d['X'].astype(np.float64), d['subj'], d['cls'], d['vid']
if args.fix_z4:
    X[subj == '4', 2::3] *= -1
tag = f"fpv{args.frames_per_video}{'_fixz4' if args.fix_z4 else ''}"
out = HERE / 'results' / tag
out.mkdir(parents=True, exist_ok=True)
labels = sorted(set(cls))


def sample_idx(mask, k, seed=42):
    rng = np.random.default_rng(seed)
    idx = []
    for v in np.unique(vid[mask]):
        iv = np.where(mask & (vid == v))[0]
        if k <= 0 or len(iv) <= k:
            idx.append(iv)
        else:  # uniforme a lo largo del video
            idx.append(iv[np.linspace(0, len(iv) - 1, k).round().astype(int)])
    return np.concatenate(idx)


def make_svc():
    return SVC(kernel='poly', C=4.5, degree=4, gamma='scale', coef0=1.1,
               class_weight='balanced', cache_size=500, random_state=42)


def metrics(y, p):
    cm = confusion_matrix(y, p, labels=labels)
    tp = np.diag(cm); fp = cm.sum(0) - tp; fn = cm.sum(1) - tp; tn = cm.sum() - tp - fp - fn
    spec = np.mean(tn / np.maximum(tn + fp, 1))
    return dict(accuracy=accuracy_score(y, p), f1_macro=f1_score(y, p, average='macro', labels=labels, zero_division=0),
                precision_macro=precision_score(y, p, average='macro', labels=labels, zero_division=0),
                recall_macro=recall_score(y, p, average='macro', labels=labels, zero_division=0),
                specificity_avg=spec, mcc=matthews_corrcoef(y, p))


def run_fold(test_subject):
    tr = sample_idx(subj != test_subject, args.frames_per_video)
    te = np.where(subj == test_subject)[0]
    t0 = time.time(); m = make_svc().fit(X[tr], cls[tr]); t_train = time.time() - t0
    t0 = time.time(); pred = m.predict(X[te]); t_inf = time.time() - t0
    fr = metrics(cls[te], pred)
    # voto mayoritario por video
    df = pd.DataFrame(dict(vid=vid[te], y=cls[te], p=pred))
    vv = df.groupby('vid').agg(y=('y', 'first'), p=('p', lambda s: s.value_counts().idxmax()))
    vm = metrics(vv.y.values, vv.p.values)
    row = dict(subject=int(test_subject), n_train=len(tr), n_test=len(te), n_sv=int(m.n_support_.sum()),
               training_time=t_train, inference_time=t_inf,
               **{k: v for k, v in fr.items()}, **{f'video_{k}': v for k, v in vm.items()})
    print(f"[fold {test_subject}] train={len(tr)} {t_train:.1f}s  inf={t_inf:.1f}s  "
          f"F1 frame={fr['f1_macro']:.3f}  acc video={vm['accuracy']:.3f}", flush=True)
    return row, df.assign(subject=test_subject)


subjects = sorted(set(subj), key=int) if args.folds == 'all' else args.folds.split(',')
res = Parallel(n_jobs=args.n_jobs, verbose=0)(delayed(run_fold)(s) for s in subjects)
rows = pd.DataFrame([r for r, _ in res]).sort_values('subject')
preds = pd.concat([p for _, p in res])
rows['num_features'] = 21
rows.to_csv(out / 'logo_metrics.csv', index=False)
preds.to_csv(out / 'logo_predictions.csv', index=False)

cols = ['f1_macro', 'accuracy', 'precision_macro', 'recall_macro', 'specificity_avg', 'mcc',
        'video_accuracy', 'video_f1_macro', 'training_time', 'inference_time']
summary = rows[cols].agg(['mean', 'std']).T
print(rows[['subject', 'f1_macro', 'accuracy', 'video_accuracy', 'training_time']].round(4).to_string(index=False))
print(summary.round(4).to_string())
summary.to_csv(out / 'logo_summary.csv')

# matriz de confusión global (nivel frame)
cm = confusion_matrix(preds.y, preds.p, labels=labels, normalize='true')
pd.DataFrame(cm, index=labels, columns=labels).round(4).to_csv(out / 'confusion_frame_norm.csv')
try:
    import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(13, 11))
    im = ax.imshow(cm, cmap='Blues', vmin=0, vmax=1)
    ax.set_xticks(range(len(labels)), labels, rotation=90); ax.set_yticks(range(len(labels)), labels)
    for i in range(len(labels)):
        for j in range(len(labels)):
            if cm[i, j] >= 0.05:
                ax.text(j, i, f"{cm[i, j]*100:.0f}", ha='center', va='center', fontsize=7,
                        color='white' if cm[i, j] > 0.5 else 'black')
    ax.set_xlabel('Predicho'); ax.set_ylabel('Real')
    ax.set_title(f'SVM 21 KP — LOGO 10 participantes ({tag}) — F1 macro {rows.f1_macro.mean():.3f}')
    fig.colorbar(im); fig.tight_layout(); fig.savefig(out / 'confusion_frame.png', dpi=130)
except Exception as e:
    print('sin gráfica:', e)

if args.final:
    idx = sample_idx(np.ones(len(X), bool), args.frames_per_video)
    t0 = time.time(); model = make_svc().fit(X[idx], cls[idx])
    joblib.dump(model, out / f'svm21_{tag}_final.joblib', compress=3)
    print(f'modelo final: {len(idx)} frames, {time.time()-t0:.1f}s -> {out}')
json.dump(vars(args), open(out / 'args.json', 'w'), indent=2)
