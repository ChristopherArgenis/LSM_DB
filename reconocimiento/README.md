# Reconocimiento de configuraciones manuales

Modelo para la sección **Reconocimiento** de SIGNA («Buscar con la mano»): la persona hace una
configuración manual frente a la cámara, el modelo la reconoce y la app muestra la foto del DLSM
de esa configuración y las señas que la usan.

## Contenido

| Carpeta | Qué es |
|---|---|
| `modelo/svm21_fpv100_fixz4_final.joblib` | SVM entrenado con `CM30_TSP.csv`: kernel polinomial (C 4.5, grado 4, coef0 1.1), 30 configuraciones, 63 entradas por cuadro. |
| `modelo/hand_landmarker.task` | Detector de manos de MediaPipe (21 puntos por mano). |
| `prueba/` | Página de prueba que corre el modelo en el navegador, con cámara, video o foto. |
| `scripts/Diana'CM/` | Proceso del asesor: extracción con MediaPipe, proyección a la palma (`Preprocesamiento/`), filtros y entrenamiento del SVM (`Scripts/`). |
| `scripts/svm21/` | Armado de los cuadros y entrenamiento del modelo `svm21_fpv100_fixz4`. |
| `scripts/webcam_app/` | App en Flask que clasifica en vivo con la cámara (`python app.py`). |

## Cómo funciona

1. MediaPipe detecta los 21 puntos de la mano en 3D (world landmarks).
2. Los puntos se proyectan a la palma, igual que `LandmarkLocalProjectorNew` del asesor: origen en la muñeca,
   eje Y hacia el nudillo medio, eje X de índice a meñique y escala = largo muñeca–nudillo medio.
   La mano izquierda se refleja.
3. El SVM vota entre las 30 configuraciones.
4. Un **retraso** (ventana de 8 cuadros, confirmar 5) evita que el resultado salte entre configuraciones:
   solo cambia cuando otra gana unos 0.3 s seguidos.

La mano se toma **siempre como derecha** por defecto, porque MediaPipe confundió la mano en 15 de 221 fotos del DLSM.

## Resultados con las fotos del DLSM

Reconoce 25 de las 27 configuraciones que tienen foto. N y P (fotos de lado) fallan, y Dedo-Anular,
Dedo-Medio y Pico no tienen foto en el DLSM.

## Página de prueba

En Windows: doble clic en `prueba/iniciar_prueba.bat` (necesita Python) y se abre `http://localhost:8765`.
En la página, el modelo está convertido a JavaScript (`cm30.json` + `cm30.b64.txt`) y todo corre en el navegador.
