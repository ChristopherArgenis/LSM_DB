"""App Flask: clasificación de configuraciones manuales (CM30) en vivo con la cámara.

Modelo: SVM 21 KP (poly, C=4.5, grado 4, coef0=1.1), entrenado con 100 frames/video
y corrección de z del participante 4  ->  svm21/results/fpv100_fixz4/.

Preprocesamiento idéntico al del entrenamiento:
  1. MediaPipe HandLandmarker -> hand_world_landmarks (21 x xyz), 1 mano.
  2. Mano izquierda: se invierte x (se convierte a mano derecha), como en LandmarkLocalProjectorNew.
  3. Proyección local: origen en la muñeca (KP0), eje Y = muñeca->KP9, eje X = KP5->KP17
     ortogonalizado, eje Z = X x Y, escala 1/|KP9-KP0|.

Uso:
  python app.py [--camera 0] [--port 5000] [--window 15]
  y abrir http://127.0.0.1:5000
"""
import argparse, threading, time
from collections import Counter, deque
from pathlib import Path

import cv2
import joblib
import mediapipe as mp
import numpy as np
from flask import Flask, Response, jsonify, render_template_string
from mediapipe.tasks.python import BaseOptions, vision

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / 'svm21' / 'results' / 'fpv100_fixz4' / 'svm21_fpv100_fixz4_final.joblib'
HAND_TASK = ROOT / "Diana'CM" / 'models' / 'hand_landmarker.task'

ap = argparse.ArgumentParser()
ap.add_argument('--camera', type=int, default=0)
ap.add_argument('--port', type=int, default=5000)
ap.add_argument('--window', type=int, default=15, help='frames para el voto mayoritario')
args = ap.parse_args()

svm = joblib.load(MODEL_PATH)
CLASSES = svm.classes_
HAND_CONNECTIONS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
                    (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (0, 17),
                    (17, 18), (18, 19), (19, 20)]


def project(points, is_left):
    """points: (21,3) world landmarks -> vector (63,) en el sistema local de la palma."""
    p = points.astype(np.float64).copy()
    if is_left:
        p[:, 0] *= -1
    eps = np.finfo(float).eps
    wrist, idx, mid, pinky = p[0], p[5], p[9], p[17]
    v_mid = mid - wrist
    n_mid = np.linalg.norm(v_mid) + eps
    y_ax = v_mid / n_mid
    v_tr = pinky - idx
    v_tr = v_tr - np.dot(v_tr, y_ax) * y_ax
    x_ax = v_tr / (np.linalg.norm(v_tr) + eps)
    z_ax = np.cross(x_ax, y_ax)
    z_ax /= np.linalg.norm(z_ax) + eps
    t = p - wrist
    return (np.stack([t @ x_ax, t @ y_ax, t @ z_ax], 1) / n_mid).reshape(-1)


class Engine:
    def __init__(self):
        self.lock = threading.Lock()
        self.jpeg = None
        self.state = dict(hand=False, frame_pred=None, pred=None, conf=0.0, top=[], handedness=None, fps=0.0)
        self.votes = deque(maxlen=args.window)
        self.running = True
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        opts = vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(HAND_TASK)),
            running_mode=vision.RunningMode.VIDEO, num_hands=1,
            min_hand_detection_confidence=0.5, min_tracking_confidence=0.5)
        landmarker = vision.HandLandmarker.create_from_options(opts)
        cap = cv2.VideoCapture(args.camera, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap = cv2.VideoCapture(args.camera)
        t0, last_ts, fps = time.time(), -1, 0.0
        while self.running:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.05); continue
            tic = time.time()
            ts = int((tic - t0) * 1000)
            if ts <= last_ts:
                ts = last_ts + 1
            last_ts = ts
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)

            st = dict(hand=False, frame_pred=None, top=[], handedness=None)
            h, w = frame.shape[:2]
            if res.hand_world_landmarks:
                world = np.array([[l.x, l.y, l.z] for l in res.hand_world_landmarks[0]])
                # La imagen de la cámara no está espejada: MediaPipe etiqueta "Left" a la mano
                # derecha del usuario (mismo criterio que _handedness_normalizada al extraer).
                mp_label = res.handedness[0][0].category_name
                user_hand = 'right' if mp_label == 'Left' else 'left'
                feat = project(world, is_left=(user_hand == 'left'))[None]
                scores = svm.decision_function(feat)[0]
                order = np.argsort(scores)[::-1]
                pred = CLASSES[order[0]]
                self.votes.append(pred)
                st.update(hand=True, frame_pred=str(pred), handedness=user_hand,
                          top=[[str(CLASSES[i]), float(scores[i])] for i in order[:5]])
                # dibujar esqueleto
                pts = [(int(l.x * w), int(l.y * h)) for l in res.hand_landmarks[0]]
                for a, b in HAND_CONNECTIONS:
                    cv2.line(frame, pts[a], pts[b], (80, 220, 120), 2)
                for q in pts:
                    cv2.circle(frame, q, 4, (40, 90, 255), -1)
            else:
                if self.votes:
                    self.votes.popleft()

            if self.votes:
                lab, n = Counter(self.votes).most_common(1)[0]
                st.update(pred=str(lab), conf=n / len(self.votes))
            else:
                st.update(pred=None, conf=0.0)

            fps = 0.9 * fps + 0.1 / max(time.time() - tic, 1e-3) if fps else 1 / max(time.time() - tic, 1e-3)
            st['fps'] = round(fps, 1)
            view = cv2.flip(frame, 1)  # vista tipo espejo para el usuario
            ok, buf = cv2.imencode('.jpg', view, [cv2.IMWRITE_JPEG_QUALITY, 80])
            with self.lock:
                self.state = st
                if ok:
                    self.jpeg = buf.tobytes()
        cap.release()


app = Flask(__name__)
engine = Engine()

PAGE = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<title>CM30 · SVM 21 KP en vivo</title>
<style>
 body{margin:0;font-family:system-ui,Segoe UI,sans-serif;background:#111418;color:#e8eaed;display:flex;gap:24px;padding:24px;box-sizing:border-box;min-height:100vh}
 .cam{flex:1;display:flex;align-items:flex-start;justify-content:center}
 .cam img{max-width:100%;border-radius:12px;background:#000}
 .panel{width:320px}
 h1{font-size:15px;font-weight:600;color:#9aa0a6;margin:0 0 16px}
 .pred{font-size:88px;font-weight:700;line-height:1;margin:8px 0}
 .muted{color:#9aa0a6;font-size:13px}
 .bar{height:8px;background:#2a2f36;border-radius:4px;overflow:hidden;margin:6px 0 18px}
 .bar>div{height:100%;background:#4f8cff;transition:width .15s}
 table{width:100%;border-collapse:collapse;font-size:14px}
 td{padding:5px 0;border-bottom:1px solid #22272e}
 td.s{text-align:right;color:#9aa0a6;font-variant-numeric:tabular-nums}
</style></head><body>
<div class="cam"><img src="/video" alt="cámara"></div>
<div class="panel">
 <h1>SVM 21 KP · poly C=4.5 · grado 4 · coef0=1.1</h1>
 <div class="muted">Predicción (voto de {{win}} frames)</div>
 <div class="pred" id="pred">—</div>
 <div class="bar"><div id="conf" style="width:0%"></div></div>
 <div class="muted" id="info">Esperando mano…</div>
 <h1 style="margin-top:24px">Top 5 del frame actual</h1>
 <table id="top"></table>
</div>
<script>
async function tick(){
 try{
  const s=await (await fetch('/state')).json();
  document.getElementById('pred').textContent=s.pred??'—';
  document.getElementById('conf').style.width=(s.conf*100).toFixed(0)+'%';
  document.getElementById('info').textContent=s.hand
    ?`Mano ${s.handedness==='right'?'derecha':'izquierda'} · frame: ${s.frame_pred} · consenso ${(s.conf*100).toFixed(0)}% · ${s.fps} fps`
    :`Sin mano detectada · ${s.fps} fps`;
  document.getElementById('top').innerHTML=s.top.map(([c,v])=>`<tr><td>${c}</td><td class="s">${v.toFixed(2)}</td></tr>`).join('');
 }catch(e){}
 setTimeout(tick,120);
}
tick();
</script></body></html>"""


@app.route('/')
def index():
    return render_template_string(PAGE, win=args.window)


@app.route('/state')
def state():
    with engine.lock:
        return jsonify(engine.state)


@app.route('/video')
def video():
    def gen():
        while True:
            with engine.lock:
                jpg = engine.jpeg
            if jpg:
                yield b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + jpg + b'\r\n'
            time.sleep(0.03)
    return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame')


if __name__ == '__main__':
    print(f'Modelo: {MODEL_PATH}\nAbrir http://127.0.0.1:{args.port}')
    app.run(host='127.0.0.1', port=args.port, threaded=True, debug=False)
