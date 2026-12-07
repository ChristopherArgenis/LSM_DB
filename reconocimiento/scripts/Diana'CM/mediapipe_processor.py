"""
Clase principal del procesador MediaPipe.

Coordina:
- Inicialización de detectores.
- Procesamiento de imágenes/videos.
- Dibujo de anotaciones.
- Exportación de datos.

Trazabilidad del flujo:
1) `archivos_entrada` ->
2) detector por `modelo` ->
3) `drawing.dibujar_frame()` ->
4) exportación temporal a disco (chunks) ->
5) archivos de salida (imagen/video/csv consolidado).
"""

import os
import traceback
import csv
import hashlib
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple, Union

import cv2
import mediapipe as mp
import numpy as np


from config import get_model_registry
from data_exporter import guardar_datos_extraidos
from drawing import dibujar_frame


def _run_single_file_with_config(config: Dict[str, Any], archivo_path: str) -> Dict[str, Any]:
    pid = os.getpid()
    print(f"[PID: {pid}] Iniciando procesamiento: {archivo_path}")
    
    try:
        subprocesador = MediaPipeProcessor(
            archivos_entrada=archivo_path,
            procesamiento=(config['modo_procesamiento'], config['modelos']),
            coordenadas_extraer=config['coordenadas_extraer'],
            keypoints_extraer=config['keypoints_extraer'],
            directorio_salida=config['directorio_salida'],
            video_anotado=config['video_anotado'],
            video_landmarks=config['video_landmarks'],
            superponer_modelos=config['superponer_modelos'],
            estilo_holistic=config['estilo_holistic'],
            salida_csv=config['salida_csv'],
            csv_acumulado=config['csv_acumulado'],
            csv_acumulado_nombre=config.get('csv_acumulado_nombre'),
            csv_acumulado_run_id=config['csv_acumulado_run_id'],
            gpu=config['gpu'],
            paralelizacion=None,
            landmark_space=config.get('landmark_space', 'normalized'),
            keep_models=config.get('keep_models'),
            unir_manos=config.get('unir_manos'),
            columnas_fijas=config.get('columnas_fijas', False),
        )
        subprocesador._es_subproceso = True
        subprocesador.procesar()
        
        print(f"[PID: {pid}] Finalizado con éxito: {archivo_path}")
        return {'archivo': archivo_path, 'estado': 'exito', 'error': None}
        
    except Exception as e:
        error_trace = traceback.format_exc()
        print(f"[PID: {pid}] Error prematuro en: {archivo_path}\n{error_trace}")
        return {'archivo': archivo_path, 'estado': 'error', 'error': str(e)}


class _SolutionsWrapper:
    """Adaptador unificado para modelos de `mediapipe.solutions`."""

    def __init__(self, modelo_name: str, modo_procesamiento: str):
        try:
            from mediapipe import solutions
        except ImportError as e:
            raise ImportError(f"No se pudo importar mediapipe.solutions: {e}")

        modelo_base = MediaPipeProcessor.obtener_modelo_base(modelo_name)
        static_image_mode = (modo_procesamiento == 'imagen')

        if modelo_base == 'holistic':
            self._solution = solutions.holistic.Holistic(
                static_image_mode=static_image_mode,
                model_complexity=1,
                smooth_landmarks=True,
                enable_segmentation=False,
                smooth_segmentation=True,
                refine_face_landmarks=False,
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5
            )
        elif modelo_base == 'pose':
            self._solution = solutions.pose.Pose(static_image_mode=static_image_mode, model_complexity=1)
        elif modelo_base == 'hand':
            self._solution = solutions.hands.Hands(static_image_mode=static_image_mode, max_num_hands=1)
        elif modelo_base == 'face_mesh':
            self._solution = solutions.face_mesh.FaceMesh(static_image_mode=static_image_mode, max_num_faces=1)
        else:
            raise ValueError(f"Modelo solutions no soportado: '{modelo_name}'")

    def detect(self, image: mp.Image, **kwargs) -> Any:
        _ = kwargs
        rgb = image.numpy_view()
        return self._solution.process(rgb)

    def detect_for_video(self, image: mp.Image, timestamp_ms: int, **kwargs) -> Any:
        _ = timestamp_ms, kwargs
        rgb = image.numpy_view()
        return self._solution.process(rgb)

    def close(self):
        self._solution.close()


class MediaPipeProcessor:
    """Procesa imágenes o videos con modelos MediaPipe."""

    ESTILOS_HOLISTIC_VALIDOS = {'hibrido', 'estandar'}
    FORMATOS_CSV_VALIDOS = {'vertical', 'horizontal'}
    BACKENDS_PARALELIZACION_VALIDOS = {'threadpool', 'joblib'}
    MAX_FRAMES_PER_CHUNK = 1500  # Fotogramas antes de descargar datos a disco

    @staticmethod
    def obtener_modelo_base(modelo_name: str) -> str:
        if modelo_name.endswith('_task'):
            return modelo_name[:-5]
        if modelo_name.endswith('_solutions'):
            return modelo_name[:-10]
        return modelo_name

    @staticmethod
    def es_modelo_solutions(modelo_name: str) -> bool:
        return modelo_name.endswith('_solutions')

    @staticmethod
    def parsear_nombre_archivo(archivo_path: str) -> Dict[str, str]:
        metadata = {
            'participante': '',
            'clase': '',
            'variacion': '',
            'caracteristicas': '',
        }

        nombre_base = os.path.splitext(os.path.basename(archivo_path))[0].strip()
        if not nombre_base:
            return metadata

        match_base = re.match(r'^P(\d+)_(.+)$', nombre_base)
        if not match_base:
            return metadata

        participante = match_base.group(1)
        metadata['participante'] = participante
        resto = match_base.group(2).strip()
        if not resto:
            return metadata

        match_variacion = re.search(r'(?:^|_)V(\d+)(?:[-_](.+))?$', resto, flags=re.IGNORECASE)
        if not match_variacion:
            metadata['clase'] = resto
            return metadata

        inicio_token_variacion = match_variacion.start()
        clase = resto[:inicio_token_variacion].rstrip('_').strip()
        metadata['clase'] = clase
        metadata['variacion'] = match_variacion.group(1)

        caracteristicas = match_variacion.group(2)
        if caracteristicas:
            metadata['caracteristicas'] = caracteristicas.strip()

        return metadata

    def __init__(
        self,
        archivos_entrada: Union[str, List[str]],
        procesamiento: Union[Tuple[str, Union[str, List[str]]], List[Any]],
        coordenadas_extraer: Optional[List[str]] = None,
        keypoints_extraer: Optional[Union[List[int], List[str]]] = None,
        directorio_salida: Optional[str] = None,
        video_anotado: Optional[str] = None,
        video_landmarks: Optional[str] = None,
        superponer_modelos: Optional[bool] = None,
        estilo_holistic: str = 'hibrido',
        salida_csv: Optional[Union[str, Tuple[Any, ...], List[Any], Dict[str, Any]]] = None,
        csv_acumulado: Optional[Union[str, bool]] = None,
        csv_acumulado_nombre: Optional[str] = None,
        csv_acumulado_run_id: Optional[str] = None,
        gpu: bool = False,
        paralelizacion: Optional[str] = None,
        landmark_space: Union[str, List[str], Dict[str, Union[str, List[str]]]] = 'normalized',
        keep_models: Optional[List[str]] = None,
        unir_manos: Optional[str] = None,
        columnas_fijas: bool = True,
    ):
        if not isinstance(procesamiento, (tuple, list)) or len(procesamiento) != 2:
            raise ValueError(
                "'procesamiento' debe tener formato (modo, modelos). "
                "Ejemplo: procesamiento=('video', ['holistic_task'])."
            )

        modo_cfg_raw, modelos_cfg_raw = procesamiento
        if not isinstance(modo_cfg_raw, str):
            raise ValueError("El modo en 'procesamiento' debe ser string: 'imagen' o 'video'.")

        modo_cfg = modo_cfg_raw.lower().strip()
        if modo_cfg not in {'imagen', 'video'}:
            raise ValueError(
                f"Modo '{modo_cfg_raw}' no válido en 'procesamiento'. Usa 'imagen' o 'video'."
            )

        if isinstance(modelos_cfg_raw, str):
            modelos_cfg = [modelos_cfg_raw]
        elif isinstance(modelos_cfg_raw, (list, tuple)):
            modelos_cfg = list(modelos_cfg_raw)
        else:
            raise ValueError(
                "Modelos en 'procesamiento' debe ser string o lista de strings."
            )

        if not modelos_cfg or not all(isinstance(modelo_name, str) for modelo_name in modelos_cfg):
            raise ValueError("La lista de modelos debe contener al menos un nombre válido de modelo.")

        self.archivos_entrada = [archivos_entrada] if isinstance(archivos_entrada, str) else archivos_entrada
        self.modelos = modelos_cfg
        self.modo_procesamiento = modo_cfg

        self.coordenadas_extraer = coordenadas_extraer if coordenadas_extraer is not None else ['X', 'Y', 'Z']
        self.keypoints_extraer = keypoints_extraer
        self.directorio_salida = directorio_salida

        self.video_anotado = self._normalizar_modo_salida(video_anotado, 'video_anotado')
        self.video_landmarks = self._normalizar_modo_salida(video_landmarks, 'video_landmarks')

        self.estilo_holistic = estilo_holistic.lower() if isinstance(estilo_holistic, str) else 'hibrido'

        self.exportar_datos, self.formato_csv, self.orden_columnas_horizontal = self._parsear_salida_csv(salida_csv)
        self.csv_acumulado_activo, self.csv_acumulado_ruta = self._resolver_csv_acumulado(csv_acumulado)
        self.csv_acumulado_nombre = self._normalizar_nombre_csv_acumulado(csv_acumulado_nombre)
        self.csv_acumulado_run_id = csv_acumulado_run_id

        self.gpu = bool(gpu)
        self.paralelizacion = paralelizacion
        self.backend_tipo: Optional[str] = None
        self.backend_max_workers: Optional[int] = None
        self.landmark_space = landmark_space if landmark_space is not None else 'normalized'
        if isinstance(self.landmark_space, str):
            self.landmark_space = self.landmark_space.lower()
            if self.landmark_space not in ('normalized', 'world', 'both'):
                raise ValueError("landmark_space debe ser 'normalized', 'world' o 'both'.")
        self.keep_models = keep_models
        self.unir_manos = unir_manos
        self.superponer_modelos = len(self.modelos) > 1 if superponer_modelos is None else superponer_modelos
        self.columnas_fijas = columnas_fijas

        if self.columnas_fijas and self.keep_models is None:
            inferidos = set()
            for mod in self.modelos:
                mod_str = mod.lower()
                if 'holistic' in mod_str:
                    inferidos.update(['hands', 'pose', 'face'])
                elif 'hand' in mod_str:
                    inferidos.add('hands')
                elif 'pose' in mod_str:
                    inferidos.add('pose')
                elif 'face' in mod_str:
                    inferidos.add('face')
            self.keep_models = list(inferidos) if inferidos else ['hands', 'pose', 'face']

        registry = get_model_registry()
        self.modelo_task_map = registry.task_map
        self.modelo_path_map = registry.path_map
        self.modelo_connections_map = registry.connections_map
        self.modelo_result_attr_map = registry.result_attr_map

        self._validar_opciones_visualizacion()

        self.detectors: Dict[str, Any] = {}
        self._last_video_timestamp_ms: int = -1
        self._setup_detector()

    def _normalizar_modo_salida(self, modo: Optional[str], nombre: str) -> Optional[str]:
        if modo is None: return None
        if not isinstance(modo, str): return None
        modo_limpio = modo.lower()
        if modo_limpio in ['bbox', 'cut']: return 'full'
        return modo_limpio

    def _parsear_salida_csv(
        self, salida_csv: Optional[Union[str, Tuple[Any, ...], List[Any], Dict[str, Any]]],
    ) -> Tuple[bool, Optional[str], Optional[List[str]]]:
        if salida_csv is None: return False, None, None
        if isinstance(salida_csv, str): return True, salida_csv.lower(), None

        if isinstance(salida_csv, (tuple, list)):
            if not salida_csv: raise ValueError("'salida_csv' no puede ser vacío.")
            formato = salida_csv[0]
            if not isinstance(formato, str): raise ValueError("Primer elemento debe ser string.")
            orden = salida_csv[1] if len(salida_csv) > 1 else None
            return True, formato.lower(), orden

        if isinstance(salida_csv, dict):
            formato = salida_csv.get('formato')
            orden = salida_csv.get('orden')
            if not isinstance(formato, str): raise ValueError("'formato' debe ser string.")
            return True, formato.lower(), orden

        raise ValueError("Formato de 'salida_csv' no reconocido.")

    def _validar_opciones_visualizacion(self) -> None:
        if self.estilo_holistic not in self.ESTILOS_HOLISTIC_VALIDOS:
            self.estilo_holistic = 'hibrido'
        if self.exportar_datos and self.formato_csv not in self.FORMATOS_CSV_VALIDOS:
            self.formato_csv = 'vertical'
        self._normalizar_csv_acumulado()
        self._normalizar_paralelizacion()

    def _normalizar_csv_acumulado(self) -> None:
        if self.csv_acumulado_ruta is not None and not isinstance(self.csv_acumulado_ruta, str):
            self.csv_acumulado_ruta = None
        if not self.exportar_datos and self.csv_acumulado_activo:
            self.csv_acumulado_activo = False
        if self.csv_acumulado_activo and not self.csv_acumulado_run_id:
            self.csv_acumulado_run_id = uuid.uuid4().hex

    def _parsear_paralelizacion(self) -> Tuple[Optional[str], Optional[int]]:
        if self.paralelizacion is None or not isinstance(self.paralelizacion, str):
            return None, None
        texto = self.paralelizacion.lower().strip()
        if ':' not in texto: return texto, None
        backend_tipo, workers_str = texto.split(':', 1)
        try:
            backend_workers = int(workers_str.strip())
        except ValueError:
            backend_workers = None
        return backend_tipo.strip(), backend_workers

    def _normalizar_paralelizacion(self) -> None:
        backend_tipo, backend_workers = self._parsear_paralelizacion()
        if backend_tipo not in self.BACKENDS_PARALELIZACION_VALIDOS:
            self.backend_tipo = None
            self.backend_max_workers = None
            return
        if backend_workers is not None and (not isinstance(backend_workers, int) or backend_workers == 0 or backend_workers < -1):
            backend_workers = None
        self.backend_tipo = backend_tipo
        self.backend_max_workers = backend_workers

    def _resolver_csv_acumulado(
        self, csv_acumulado: Optional[Union[str, bool]],
    ) -> Tuple[bool, Optional[str]]:
        if isinstance(csv_acumulado, bool): return csv_acumulado, None
        if isinstance(csv_acumulado, str): return True, csv_acumulado
        return False, None

    def _normalizar_nombre_csv_acumulado(self, nombre_csv_acumulado: Optional[str]) -> Optional[str]:
        if not isinstance(nombre_csv_acumulado, str):
            return None

        nombre_limpio = os.path.basename(nombre_csv_acumulado.strip())
        if not nombre_limpio:
            return None

        nombre_base, extension = os.path.splitext(nombre_limpio)
        if not nombre_base:
            return None

        return f"{nombre_base}{extension or '.csv'}"

    def _setup_detector(self) -> None:
        try:
            from mediapipe.tasks.python import vision
            vision_available = True
        except ImportError:
            vision_available = False

        for modelo_name in self.modelos:
            if self.es_modelo_solutions(modelo_name):
                self.detectors[modelo_name] = _SolutionsWrapper(modelo_name, self.modo_procesamiento)
                continue

            if not vision_available:
                raise ImportError(f"No se pudo importar mediapipe.tasks.python.vision para usar el modelo {modelo_name}")

            running_mode = vision.RunningMode.VIDEO if self.modo_procesamiento == 'video' else vision.RunningMode.IMAGE
            task_class = self.modelo_task_map.get(modelo_name)
            model_path = self.modelo_path_map.get(modelo_name)
            if not task_class or not model_path: continue

            options = self._build_task_options(task_class, model_path, running_mode)
            if options:
                self.detectors[modelo_name] = task_class.create_from_options(options)

    def _build_task_options(self, task_class: Any, model_path: str, running_mode: Any) -> Optional[Any]:
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision

        with open(model_path, 'rb') as f:
            model_buffer = f.read()

        delegate = python.BaseOptions.Delegate.GPU if self.gpu else python.BaseOptions.Delegate.CPU
        base_options = python.BaseOptions(model_asset_buffer=model_buffer, delegate=delegate)

        if task_class == vision.PoseLandmarker:
            return vision.PoseLandmarkerOptions(base_options=base_options, running_mode=running_mode, num_poses=1)
        if task_class == vision.HandLandmarker:
            return vision.HandLandmarkerOptions(base_options=base_options, running_mode=running_mode, num_hands=1)
        if task_class == vision.FaceLandmarker:
            return vision.FaceLandmarkerOptions(
                base_options=base_options, running_mode=running_mode, num_faces=1,
                min_face_detection_confidence=0.5, min_face_presence_confidence=0.5,
                output_face_blendshapes=True, output_facial_transformation_matrixes=True,
            )
        if task_class == vision.HolisticLandmarker:
            return vision.HolisticLandmarkerOptions(base_options=base_options, running_mode=running_mode)
        return None

    def _get_output_path(self, input_path: str, suffix: str, models_str: str) -> str:
        base, _ = os.path.splitext(os.path.basename(input_path))
        new_name = f"{base}_{models_str}{suffix}"
        if self.directorio_salida:
            os.makedirs(self.directorio_salida, exist_ok=True)
            return os.path.join(self.directorio_salida, new_name)
        return os.path.join(os.path.dirname(input_path), new_name)

    def _draw_result_on_frame(
        self, frame: np.ndarray, result: Any, modelo_name: str, modo_visualizacion: str, landmarks_only: bool,
    ) -> np.ndarray:
        return dibujar_frame(
            frame, result, modo_visualizacion, landmarks_only, modelo_name,
            self.modelo_result_attr_map, self.estilo_holistic,
        )

    def _get_csv_acumulado_ruta(self, modelo_csv: str) -> str:
        nombre_base = self.csv_acumulado_nombre or f"{modelo_csv}_data_acumulado.csv"

        if self.csv_acumulado_ruta:
            base_path = self.csv_acumulado_ruta
            base_dir = os.path.dirname(base_path)
            if base_dir: os.makedirs(base_dir, exist_ok=True)
            if len(self.modelos) <= 1: return base_path
            base, ext = os.path.splitext(base_path)
            ext = ext or '.csv'
            return f"{base}_{modelo_csv}{ext}"

        if self.directorio_salida:
            os.makedirs(self.directorio_salida, exist_ok=True)
            if len(self.modelos) <= 1:
                return os.path.join(self.directorio_salida, nombre_base)
            base, ext = os.path.splitext(nombre_base)
            ext = ext or '.csv'
            return os.path.join(self.directorio_salida, f"{base}_{modelo_csv}{ext}")

        first_input = self.archivos_entrada[0]
        if len(self.modelos) <= 1:
            return os.path.join(os.path.dirname(first_input), nombre_base)
        base, ext = os.path.splitext(nombre_base)
        ext = ext or '.csv'
        return os.path.join(os.path.dirname(first_input), f"{base}_{modelo_csv}{ext}")

    def _get_csv_chunk_path(self, archivo_path: str, modelo_csv: str, chunk_idx: int) -> str:
        final_path = self._get_csv_acumulado_ruta(modelo_csv)
        chunks_dir = os.path.join(os.path.dirname(final_path), '_csv_chunks')
        os.makedirs(chunks_dir, exist_ok=True)

        # Obtener el nombre del archivo sin la extensión
        nombre_base = os.path.splitext(os.path.basename(archivo_path))[0]
        
        archivo_hash = hashlib.sha1(os.path.abspath(archivo_path).encode('utf-8')).hexdigest()[:8]
        run_id = self.csv_acumulado_run_id or 'run'
        pid = os.getpid()
        
        # Incluir el nombre_base en la estructura del archivo
        nombre_chunk = f"{modelo_csv}__{run_id}__{nombre_base}_{archivo_hash}_p{pid}_{chunk_idx:06d}.csv"
        
        return os.path.join(chunks_dir, nombre_chunk)
    def _listar_csv_chunks(self, modelo_csv: str) -> List[str]:
        final_path = self._get_csv_acumulado_ruta(modelo_csv)
        chunks_dir = os.path.join(os.path.dirname(final_path), '_csv_chunks')
        if not os.path.isdir(chunks_dir): return []

        run_id = self.csv_acumulado_run_id or 'run'
        prefijo = f"{modelo_csv}__{run_id}__"
        chunks = [
            os.path.join(chunks_dir, nombre)
            for nombre in os.listdir(chunks_dir)
            if nombre.startswith(prefijo) and nombre.endswith('.csv')
        ]
        return sorted(chunks)

    def _consolidar_chunks_csv(self, chunk_paths: List[str], output_csv_path: str) -> None:
        if not chunk_paths: return

        columnas_dict = {}
        for chunk_path in chunk_paths:
            with open(chunk_path, 'r', newline='', encoding='utf-8') as chunk_file:
                reader = csv.reader(chunk_file)
                header = next(reader, None)
                if header:
                    for col in header:
                        columnas_dict[col] = None
        columnas = list(columnas_dict.keys())
        if not columnas: return

        output_dir = os.path.dirname(output_csv_path)
        if output_dir: os.makedirs(output_dir, exist_ok=True)

        temp_output_path = f"{output_csv_path}.tmp"
        
        try:
            with open(temp_output_path, 'w', newline='', encoding='utf-8') as out_file:
                writer = csv.DictWriter(out_file, fieldnames=columnas, extrasaction='ignore')
                writer.writeheader()
                for chunk_path in chunk_paths:
                    with open(chunk_path, 'r', newline='', encoding='utf-8') as chunk_file:
                        reader = csv.DictReader(chunk_file)
                        for row in reader:
                            writer.writerow(row)
                            
            os.replace(temp_output_path, output_csv_path)

        finally:
            if os.path.exists(temp_output_path):
                try: os.remove(temp_output_path)
                except OSError: pass
            # Comentar las siguientes líneas para conservar los chunks
            # for chunk_path in chunk_paths:
            #    try: os.remove(chunk_path)
            #    except OSError: pass

    def _consolidar_csv_acumulado(self) -> None:
        if not self.exportar_datos: return

        modelos_csv = ["-".join(self.modelos)] if len(self.modelos) <= 1 else list(self.modelos)
        for modelo_csv in modelos_csv:
            chunk_paths = self._listar_csv_chunks(modelo_csv)
            if not chunk_paths: continue
            
            output_csv_path = self._get_csv_acumulado_ruta(modelo_csv)
            self._consolidar_chunks_csv(chunk_paths, output_csv_path)

    def _export_csv_chunk(
        self, archivo_path: str, data: List[Dict[str, Any]], chunk_idx: int, total_frames: Optional[int] = None,
    ) -> None:
        if not self.exportar_datos or not data: return

        metadata_archivo = self.parsear_nombre_archivo(archivo_path)
        input_source = os.path.basename(archivo_path)

        if len(self.modelos) <= 1:
            models_str = "-".join(self.modelos)
            csv_path = self._get_csv_chunk_path(archivo_path, models_str, chunk_idx)
            guardar_datos_extraidos(
                data, csv_path, self.modelo_result_attr_map, self.modo_procesamiento,
                self.keypoints_extraer, self.coordenadas_extraer, self.formato_csv or 'vertical',
                self.orden_columnas_horizontal, append=False, input_source=input_source,
                input_metadata=metadata_archivo, total_frames=total_frames,
                landmark_space=self.landmark_space,
                keep_models=self.keep_models,
                unir_manos=self.unir_manos,
                columnas_fijas=self.columnas_fijas,
            )
            return

        for modelo_name in self.modelos:
            data_modelo = [item for item in data if item.get('modelo') == modelo_name]
            if not data_modelo: continue

            csv_path = self._get_csv_chunk_path(archivo_path, modelo_name, chunk_idx)
            guardar_datos_extraidos(
                data_modelo, csv_path, self.modelo_result_attr_map, self.modo_procesamiento,
                self.keypoints_extraer, self.coordenadas_extraer, self.formato_csv or 'vertical',
                self.orden_columnas_horizontal, append=False, input_source=input_source,
                input_metadata=metadata_archivo, total_frames=total_frames,
                landmark_space=self.landmark_space,
                keep_models=self.keep_models,
                unir_manos=self.unir_manos,
                columnas_fijas=self.columnas_fijas,
            )

    def _close_all_detectors(self) -> None:
        for detector in self.detectors.values():
            detector.close()

    def _resolver_max_workers(self) -> int:
        requested_workers = self.backend_max_workers
        if requested_workers == -1: requested_workers = os.cpu_count() or 1
        if isinstance(requested_workers, int) and requested_workers > 0:
            return max(1, min(requested_workers, len(self.archivos_entrada)))
        return max(1, min(os.cpu_count() or 1, len(self.archivos_entrada)))

    def _crear_subprocesador(self, archivo_path: str) -> 'MediaPipeProcessor':
        csv_acumulado_param = self.csv_acumulado_ruta if self.csv_acumulado_ruta is not None else self.csv_acumulado_activo
        procesador = MediaPipeProcessor(
            archivos_entrada=archivo_path,
            procesamiento=(self.modo_procesamiento, self.modelos),
            coordenadas_extraer=self.coordenadas_extraer,
            keypoints_extraer=self.keypoints_extraer,
            directorio_salida=self.directorio_salida,
            video_anotado=self.video_anotado,
            video_landmarks=self.video_landmarks,
            superponer_modelos=self.superponer_modelos,
            estilo_holistic=self.estilo_holistic,
            salida_csv=(self.formato_csv, self.orden_columnas_horizontal) if self.exportar_datos else None,
            csv_acumulado=csv_acumulado_param,
            csv_acumulado_nombre=self.csv_acumulado_nombre,
            csv_acumulado_run_id=self.csv_acumulado_run_id,
            gpu=self.gpu,
            paralelizacion=None,
            landmark_space=self.landmark_space,
            keep_models=self.keep_models,
            unir_manos=self.unir_manos,
            columnas_fijas=self.columnas_fijas,
        )
        # Bandera para evitar que el worker consolide prematuramente el CSV global
        procesador._es_subproceso = True
        return procesador

    def _serializar_configuracion_subproceso(self) -> Dict[str, Any]:
        csv_acumulado_param = self.csv_acumulado_ruta if self.csv_acumulado_ruta is not None else self.csv_acumulado_activo
        return {
            'modelos': self.modelos,
            'modo_procesamiento': self.modo_procesamiento,
            'coordenadas_extraer': self.coordenadas_extraer,
            'keypoints_extraer': self.keypoints_extraer,
            'directorio_salida': self.directorio_salida,
            'video_anotado': self.video_anotado,
            'video_landmarks': self.video_landmarks,
            'superponer_modelos': self.superponer_modelos,
            'estilo_holistic': self.estilo_holistic,
            'salida_csv': (self.formato_csv, self.orden_columnas_horizontal) if self.exportar_datos else None,
            'csv_acumulado': csv_acumulado_param,
            'csv_acumulado_nombre': self.csv_acumulado_nombre,
            'csv_acumulado_run_id': self.csv_acumulado_run_id,
            'gpu': self.gpu,
            'landmark_space': self.landmark_space,
            'keep_models': self.keep_models,
            'unir_manos': self.unir_manos,
            'columnas_fijas': self.columnas_fijas,
        }

    def _procesar_archivo_en_worker(self, archivo_path: str) -> None:
        subprocesador = self._crear_subprocesador(archivo_path)
        subprocesador.procesar()

    def _procesar_archivos_en_paralelo(self) -> None:
        max_workers = self._resolver_max_workers()
        if self.backend_tipo == 'joblib':
            self._procesar_archivos_en_paralelo_joblib(max_workers)
        else:
            self._procesar_archivos_en_paralelo_threadpool(max_workers)

    def _procesar_archivos_en_paralelo_threadpool(self, max_workers: int) -> None:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(self._procesar_archivo_en_worker, archivo_path): archivo_path for archivo_path in self.archivos_entrada}
            for future in as_completed(futures):
                try: future.result()
                except Exception as error: pass

    def _procesar_archivos_en_paralelo_joblib(self, max_workers: int) -> None:
        try:
            from joblib import Parallel, delayed
            config = self._serializar_configuracion_subproceso()
            
            # Recolectar resultados de cada trabajador
            resultados = Parallel(n_jobs=max_workers, backend='loky')(
                delayed(_run_single_file_with_config)(config, archivo_path)
                for archivo_path in self.archivos_entrada
            )
            
            # Evaluar qué procesos fallaron
            for res in resultados:
                if res['estado'] == 'error':
                    print(f"ALERTA: El archivo {res['archivo']} no finalizó correctamente. Motivo: {res['error']}")
                    
        except Exception as e:
            print(f"Error crítico en el pool de procesos de joblib: {e}")
            print("Iniciando respaldo mediante threadpool...")
            self._procesar_archivos_en_paralelo_threadpool(max_workers)

    def _procesar_archivo(self, archivo_path: str) -> None:
        if not os.path.exists(archivo_path): return
        if self.modo_procesamiento == 'imagen':
            self._procesar_imagen(archivo_path)
        elif self.modo_procesamiento == 'video':
            self._procesar_video(archivo_path)

    def procesar(self) -> None:
        try:
            if self.backend_tipo is not None and len(self.archivos_entrada) > 1:
                self._procesar_archivos_en_paralelo()
            else:
                for archivo_path in self.archivos_entrada:
                    self._procesar_archivo(archivo_path)
            
            # Consolidación final SOLO si la acumulación global está activa y no es un proceso hijo
            if self.csv_acumulado_activo and not getattr(self, '_es_subproceso', False):
                self._consolidar_csv_acumulado()
        finally:
            self._close_all_detectors()

    def _procesar_imagen(self, archivo_path: str) -> None:
        mp_image = mp.Image.create_from_file(archivo_path)
        np_image = cv2.cvtColor(mp_image.numpy_view(), cv2.COLOR_RGB2BGR)
        results_data: List[Dict[str, Any]] = []

        for modelo_name, detector in self.detectors.items():
            result = detector.detect(mp_image)
            results_data.append({'modelo': modelo_name, 'resultado': result})

        if self.exportar_datos:
            self._export_csv_chunk(archivo_path, results_data, chunk_idx=0)
            if not self.csv_acumulado_activo:
                modelos_csv = ["-".join(self.modelos)] if len(self.modelos) <= 1 else list(self.modelos)
                for modelo_csv in modelos_csv:
                    chunks = [self._get_csv_chunk_path(archivo_path, modelo_csv, 0)]
                    out_path = self._get_output_path(archivo_path, '_data.csv', modelo_csv)
                    self._consolidar_chunks_csv(chunks, out_path)

        if self.video_anotado is not None:
            self._guardar_imagenes_anotadas(archivo_path, np_image, results_data)
        if self.video_landmarks is not None:
            self._guardar_imagenes_landmarks(archivo_path, np_image, results_data)

    def _guardar_imagenes_anotadas(self, archivo_path: str, np_image: np.ndarray, results_data: List[Dict[str, Any]]) -> None:
        if self.superponer_modelos:
            img_annotated = np.copy(np_image)
            for data in results_data:
                img_annotated = self._draw_result_on_frame(img_annotated, data['resultado'], data['modelo'], self.video_anotado, False)
            models_str = "-".join(self.modelos)
            out_path = self._get_output_path(archivo_path, '_annotated.png', models_str)
            cv2.imwrite(out_path, img_annotated)
            return

        for data in results_data:
            img_annotated = self._draw_result_on_frame(np_image, data['resultado'], data['modelo'], self.video_anotado, False)
            out_path = self._get_output_path(archivo_path, '_annotated.png', data['modelo'])
            cv2.imwrite(out_path, img_annotated)

    def _guardar_imagenes_landmarks(self, archivo_path: str, np_image: np.ndarray, results_data: List[Dict[str, Any]]) -> None:
        if self.superponer_modelos:
            img_landmarks = np.zeros_like(np_image)
            for data in results_data:
                img_landmarks = self._draw_result_on_frame(img_landmarks, data['resultado'], data['modelo'], self.video_landmarks, True)
            models_str = "-".join(self.modelos)
            out_path = self._get_output_path(archivo_path, '_landmarks_only.png', models_str)
            cv2.imwrite(out_path, img_landmarks)
            return

        for data in results_data:
            img_landmarks = self._draw_result_on_frame(np.zeros_like(np_image), data['resultado'], data['modelo'], self.video_landmarks, True)
            out_path = self._get_output_path(archivo_path, '_landmarks_only.png', data['modelo'])
            cv2.imwrite(out_path, img_landmarks)

    def _procesar_video(self, archivo_path: str) -> None:
        cap = cv2.VideoCapture(archivo_path)
        fps = cap.get(cv2.CAP_PROP_FPS)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        video_writers = self._crear_video_writers(archivo_path, fps, width, height)

        all_results_data: List[Dict[str, Any]] = []
        frame_idx = 0
        chunk_idx = 0

        while cap.isOpened():
            ret, frame_bgr = cap.read()
            if not ret: break

            frame_results = self._detectar_en_frame(frame_bgr, cap, frame_idx)
            all_results_data.extend(frame_results)

            if frame_results:
                self._escribir_frames_salida(video_writers, frame_bgr, frame_results)

            frame_idx += 1

            if len(all_results_data) >= self.MAX_FRAMES_PER_CHUNK * len(self.modelos):
                self._export_csv_chunk(archivo_path, all_results_data, chunk_idx)
                all_results_data.clear()
                chunk_idx += 1

        if all_results_data:
            self._export_csv_chunk(archivo_path, all_results_data, chunk_idx, total_frames=frame_idx)

        cap.release()
        for writer in video_writers.values():
            writer.release()

        if not self.csv_acumulado_activo and self.exportar_datos:
            modelos_csv = ["-".join(self.modelos)] if len(self.modelos) <= 1 else list(self.modelos)
            for modelo_csv in modelos_csv:
                chunks_generados = [self._get_csv_chunk_path(archivo_path, modelo_csv, i) for i in range(chunk_idx + 1)]
                out_path = self._get_output_path(archivo_path, '_data.csv', modelo_csv)
                self._consolidar_chunks_csv(chunks_generados, out_path)

    def _crear_video_writers(self, archivo_path: str, fps: float, width: int, height: int) -> Dict[str, cv2.VideoWriter]:
        writers: Dict[str, cv2.VideoWriter] = {}
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')

        if self.video_anotado is not None:
            if self.superponer_modelos:
                models_str = "-".join(self.modelos)
                out_path = self._get_output_path(archivo_path, '_annotated.mp4', models_str)
                writers['annotated_superpuesto'] = cv2.VideoWriter(out_path, fourcc, fps, (width, height))
            else:
                for name in self.modelos:
                    out_path = self._get_output_path(archivo_path, '_annotated.mp4', name)
                    writers[f'annotated_{name}'] = cv2.VideoWriter(out_path, fourcc, fps, (width, height))

        if self.video_landmarks is not None:
            if self.superponer_modelos:
                models_str = "-".join(self.modelos)
                out_path = self._get_output_path(archivo_path, '_landmarks_only.mp4', models_str)
                writers['landmarks_superpuesto'] = cv2.VideoWriter(out_path, fourcc, fps, (width, height))
            else:
                for name in self.modelos:
                    out_path = self._get_output_path(archivo_path, '_landmarks_only.mp4', name)
                    writers[f'landmarks_{name}'] = cv2.VideoWriter(out_path, fourcc, fps, (width, height))

        return writers

    def _detectar_en_frame(self, frame_bgr: np.ndarray, cap: cv2.VideoCapture, frame_idx: int) -> List[Dict[str, Any]]:
        frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
        timestamp_ms = self._get_timestamp_video_monotono(cap)

        frame_results: List[Dict[str, Any]] = []
        for modelo_name, detector in self.detectors.items():
            result = detector.detect_for_video(mp_image, timestamp_ms)
            frame_results.append({'modelo': modelo_name, 'resultado': result, 'frame_idx': frame_idx})
        return frame_results

    def _get_timestamp_video_monotono(self, cap: cv2.VideoCapture) -> int:
        timestamp_ms = int(cap.get(cv2.CAP_PROP_POS_MSEC))
        if timestamp_ms < 0: timestamp_ms = 0
        if timestamp_ms <= self._last_video_timestamp_ms:
            timestamp_ms = self._last_video_timestamp_ms + 1
        self._last_video_timestamp_ms = timestamp_ms
        return timestamp_ms

    def _escribir_frames_salida(self, video_writers: Dict[str, cv2.VideoWriter], frame_bgr: np.ndarray, frame_results: List[Dict[str, Any]]) -> None:
        if self.video_anotado is not None:
            if self.superponer_modelos:
                frame_annotated = np.copy(frame_bgr)
                for res in frame_results:
                    frame_annotated = self._draw_result_on_frame(frame_annotated, res['resultado'], res['modelo'], self.video_anotado, False)
                video_writers['annotated_superpuesto'].write(frame_annotated)
            else:
                for res in frame_results:
                    frame_annotated = self._draw_result_on_frame(frame_bgr, res['resultado'], res['modelo'], self.video_anotado, False)
                    video_writers[f'annotated_{res["modelo"]}'].write(frame_annotated)

        if self.video_landmarks is not None:
            if self.superponer_modelos:
                frame_landmarks = np.zeros_like(frame_bgr)
                for res in frame_results:
                    frame_landmarks = self._draw_result_on_frame(frame_landmarks, res['resultado'], res['modelo'], self.video_landmarks, True)
                video_writers['landmarks_superpuesto'].write(frame_landmarks)
            else:
                for res in frame_results:
                    frame_landmarks = self._draw_result_on_frame(np.zeros_like(frame_bgr), res['resultado'], res['modelo'], self.video_landmarks, True)
                    video_writers[f'landmarks_{res["modelo"]}'].write(frame_landmarks)