"""
Módulo de Configuración.

Almacena los mapeos estáticos para los modelos de MediaPipe.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple, Type, Union



# Ruta base del módulo (carpeta `Class/`).
BASE_PATH = Path(__file__).parent.resolve()


@dataclass(frozen=True)
class ModelRegistry:
    """
    Contenedor tipado para la configuración de modelos.

    Ventaja: centraliza y hace explícita la traza de configuración usada
    por el procesador (detectores, rutas, conexiones y atributos de salida).
    """

    task_map: Dict[str, Type]
    path_map: Dict[str, str]
    connections_map: Dict[str, Any]
    result_attr_map: Dict[str, Union[str, List[str]]]

    def as_tuple(self) -> Tuple[Dict[str, Type], Dict[str, str], Dict[str, Any], Dict[str, Union[str, List[str]]]]:
        """Compatibilidad con la interfaz histórica basada en tupla."""
        return self.task_map, self.path_map, self.connections_map, self.result_attr_map


def _build_modelo_task_map() -> Dict[str, Type]:
    """Mapea nombre de modelo a clase de detector (Tasks o Solutions)."""
    task_map = {}
    try:
        from mediapipe.tasks.python import vision
        task_map.update({
            'pose_task': vision.PoseLandmarker,
            'hand_task': vision.HandLandmarker,
            'face_mesh_task': vision.FaceLandmarker,
            'holistic_task': vision.HolisticLandmarker,
        })
    except ImportError:
        pass

    try:
        from mediapipe import solutions
        task_map.update({
            'pose_solutions': solutions.pose.Pose,
            'hand_solutions': solutions.hands.Hands,
            'face_mesh_solutions': solutions.face_mesh.FaceMesh,
            'holistic_solutions': solutions.holistic.Holistic,
        })
    except ImportError:
        pass

    return task_map


def _build_modelo_path_map() -> Dict[str, str]:
    """Mapea nombre de modelo a ruta absoluta del archivo `.task`."""
    return {
        # --- Tasks (nombres explícitos) ---
        'pose_task': str(BASE_PATH / 'models' / 'pose_landmarker_lite.task'),
        'hand_task': str(BASE_PATH / 'models' / 'hand_landmarker.task'),
        'face_mesh_task': str(BASE_PATH / 'models' / 'face_landmarker.task'),
        'holistic_task': str(BASE_PATH / 'models' / 'holistic_landmarker.task'),
    }


def _build_modelo_connections_map() -> Dict[str, Any]:
    """Mapea nombre de modelo a conexiones usadas para dibujo."""
    connections_map = {}
    
    try:
        from mediapipe import solutions
        connections_map.update({
            'pose_task': solutions.pose.POSE_CONNECTIONS,
            'pose_solutions': solutions.pose.POSE_CONNECTIONS,

            'holistic_task': [
                solutions.holistic.POSE_CONNECTIONS,
                solutions.holistic.FACEMESH_CONTOURS,
                solutions.holistic.HAND_CONNECTIONS,
            ],
            'holistic_solutions': [
                solutions.holistic.POSE_CONNECTIONS,
                solutions.holistic.FACEMESH_CONTOURS,
                solutions.holistic.HAND_CONNECTIONS,
            ],

            'hand_task': solutions.hands.HAND_CONNECTIONS,
            'hand_solutions': solutions.hands.HAND_CONNECTIONS,

            'face_mesh_task': solutions.face_mesh.FACEMESH_TESSELATION,
            'face_mesh_solutions': solutions.face_mesh.FACEMESH_TESSELATION,
        })
    except ImportError:
        pass

    return connections_map


def _build_modelo_result_attr_map() -> Dict[str, Union[str, List[str]]]:
    """Mapea nombre de modelo a atributos de landmarks en el resultado."""
    return {
        'pose_task': 'pose_landmarks',
        'pose_solutions': 'pose_landmarks',

        'holistic_task': ['pose_landmarks', 'face_landmarks', 'left_hand_landmarks', 'right_hand_landmarks'],
        'holistic_solutions': [
            'pose_landmarks', 
            'face_landmarks', 
            'left_hand_landmarks', 
            'right_hand_landmarks'
        ],
        'hand_task': 'hand_landmarks',
        'hand_solutions': 'multi_hand_landmarks',

        'face_mesh_task': 'face_landmarks',
        'face_mesh_solutions': 'multi_face_landmarks',
    }


def get_model_maps() -> Tuple[Dict[str, Type], Dict[str, str], Dict[str, Any], Dict[str, Union[str, List[str]]]]:
    """
    Devuelve mapas de configuración para modelos MediaPipe.

    Nota: se mantiene por compatibilidad hacia atrás.
    """
    return get_model_registry().as_tuple()


def get_model_registry() -> ModelRegistry:
    """Devuelve la configuración tipada completa de los modelos."""
    return ModelRegistry(
        task_map=_build_modelo_task_map(),
        path_map=_build_modelo_path_map(),
        connections_map=_build_modelo_connections_map(),
        result_attr_map=_build_modelo_result_attr_map(),
    )