import cv2
import numpy as np
from typing import Any, Dict, Iterable, List, Optional, Set, Union


import math

# -------------------------
# Configuración visual base
# -------------------------
DEFAULT_LANDMARK_STYLE = {"color": (200, 200, 200), "thickness": 1, "circle_radius": 1}
DEFAULT_CONNECTION_STYLE = {"color": (200, 200, 200), "thickness": 1}

# Fallbacks manuales para cuando mediapipe.solutions no esté disponible.
try:
    from fallback_connections import FALLBACK_HAND_CONNECTIONS, FALLBACK_POSE_CONNECTIONS, FALLBACK_FACE_CONNECTIONS
except ImportError:
    FALLBACK_HAND_CONNECTIONS = None
    FALLBACK_POSE_CONNECTIONS = None
    FALLBACK_FACE_CONNECTIONS = None

# En modo "holistic + hibrido", filtramos estos puntos de la pose
# para que cara y manos no se conecten con el cuerpo en esa malla.
EXCLUDED_HOLISTIC_POSE_LANDMARKS: Set[int] = {
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10,
    15, 16, 17, 18, 19, 20, 21, 22,
}

def _modelo_base(modelo: str) -> str:
    if modelo.endswith('_task'):
        return modelo[:-5]
    if modelo.endswith('_solutions'):
        return modelo[:-10]
    return modelo


def get_model_connections(modelo: str) -> Any:
    """Devuelve las conexiones de MediaPipe asociadas al modelo."""
    try:
        from mediapipe import solutions
        MODEL_CONNECTIONS = {
            'pose': solutions.pose.POSE_CONNECTIONS,
            'holistic_pose': solutions.pose.POSE_CONNECTIONS,
            'holistic_face': solutions.face_mesh.FACEMESH_TESSELATION,
            'holistic_hand': solutions.hands.HAND_CONNECTIONS,
            'hand': solutions.hands.HAND_CONNECTIONS,
            'face_mesh': solutions.face_mesh.FACEMESH_TESSELATION,
        }
        return MODEL_CONNECTIONS.get(_modelo_base(modelo))
    except ImportError:
        # Fallbacks si solutions no existe
        base = _modelo_base(modelo)
        if base in ('pose', 'holistic_pose'):
            return FALLBACK_POSE_CONNECTIONS
        if base in ('hand', 'holistic_hand'):
            return FALLBACK_HAND_CONNECTIONS
        if base in ('face_mesh', 'holistic_face'):
            return FALLBACK_FACE_CONNECTIONS
        return None


def _normalizar_result_attrs(result_attrs: Union[str, List[str], None]) -> List[str]:
    """Convierte un atributo único o lista de atributos a lista uniforme."""
    if result_attrs is None:
        return []
    return [result_attrs] if isinstance(result_attrs, str) else result_attrs


def _obtener_conexiones_por_atributo(
    modelo: str,
    attr_name: str,
    excluded_landmarks: Set[int],
) -> Any:
    """
    Devuelve las conexiones correctas para el atributo actual.

    Reglas:
    - En `pose`, usa conexiones completas (comportamiento original).
    - En `holistic`, la malla de `pose` puede filtrarse para evitar conexiones
    en cara/manos cuando se usa el estilo personalizado "hibrido".
    """
    base_connections = None
    modelo_base = _modelo_base(modelo)

    if modelo_base == 'holistic':
        if 'pose' in attr_name:
            base_connections = get_model_connections('holistic_pose')
        elif 'face' in attr_name:
            base_connections = get_model_connections('holistic_face')
        elif 'hand' in attr_name:
            base_connections = get_model_connections('holistic_hand')
    else:
        base_connections = get_model_connections(modelo_base)

    if not base_connections:
        return None

    # Pose normal: no filtrado.
    if modelo_base == 'pose':
        return base_connections

    # Si no aplica filtrado, se devuelven conexiones originales.
    if not excluded_landmarks or 'pose' not in attr_name:
        return base_connections

    # Filtrado para pose dentro de holistic.
    return frozenset(
        (p1, p2)
        for p1, p2 in base_connections
        if p1 not in excluded_landmarks and p2 not in excluded_landmarks
    )


def _iterar_landmark_lists(modelo: str, landmark_lists: Any) -> Iterable[Any]:
    """Normaliza el contenedor para iterar landmarks de forma consistente."""
    if _modelo_base(modelo) == 'holistic':
        return [landmark_lists]
    return landmark_lists if isinstance(landmark_lists, list) else [landmark_lists]


def _to_proto_landmarks(landmark_list: Any) -> Any:
    """Convierte landmarks al formato Proto esperado por `draw_landmarks`."""
    try:
        from mediapipe.framework.formats import landmark_pb2
    except ImportError:
        return landmark_list

    if isinstance(landmark_list, landmark_pb2.NormalizedLandmarkList):
        return landmark_list

    proto_landmarks = landmark_pb2.NormalizedLandmarkList()
    proto_landmarks.landmark.extend([
        landmark_pb2.NormalizedLandmark(x=l.x, y=l.y, z=l.z)
        for l in landmark_list
    ])
    return proto_landmarks


def _normalizar_landmarks_para_dibujo(landmark_data: Any) -> Optional[Any]:
    """Normaliza landmarks tasks/solutions al formato proto para dibujo."""
    if not landmark_data:
        return None

    try:
        from mediapipe.framework.formats import landmark_pb2
        if isinstance(landmark_data, landmark_pb2.NormalizedLandmarkList):
            return landmark_data
    except ImportError:
        pass

    if hasattr(landmark_data, 'landmark'):
        return _to_proto_landmarks(landmark_data)

    if isinstance(landmark_data, list):
        if not landmark_data:
            return None
        return _to_proto_landmarks(landmark_data)

    return None


def _obtener_landmark_por_indice(landmark_data: Any, indice: int) -> Optional[Any]:
    """Obtiene un landmark por índice para estructuras tasks/solutions."""
    if not landmark_data:
        return None

    if hasattr(landmark_data, 'landmark'):
        landmarks = landmark_data.landmark
    elif isinstance(landmark_data, list):
        landmarks = landmark_data
    else:
        return None

    if indice < 0 or indice >= len(landmarks):
        return None

    return landmarks[indice]


def _conectar_puntos_manual(
    image: np.ndarray,
    landmark_a: Any,
    landmark_b: Any,
    color: tuple,
    thickness: int,
) -> None:
    """Dibuja una línea manual entre dos landmarks (ej. codo con muñeca en holistic)."""
    height, width, _ = image.shape
    start_point = (int(landmark_a.x * width), int(landmark_a.y * height))
    end_point = (int(landmark_b.x * width), int(landmark_b.y * height))
    cv2.line(image, start_point, end_point, color, thickness)


def _draw_landmarks_opencv(
    image: np.ndarray,
    landmark_list: Any,
    connections: Any,
    color: tuple = (200, 200, 200),
    thickness: int = 1,
    circle_radius: int = 1
) -> None:
    """Fallback manual para dibujar landmarks si `solutions` no está disponible."""
    if not landmark_list:
        return
        
    height, width, _ = image.shape
    
    # Extraer los landmarks ya sea desde un contenedor (como en proto o Tasks) o lista.
    landmarks = landmark_list.landmark if hasattr(landmark_list, 'landmark') else landmark_list
    
    # Mapear coordenadas a píxeles
    pts = {}
    for i, lm in enumerate(landmarks):
        if hasattr(lm, 'x') and hasattr(lm, 'y'):
            x_px = min(math.floor(lm.x * width), width - 1)
            y_px = min(math.floor(lm.y * height), height - 1)
            pts[i] = (x_px, y_px)
            # Dibujar el punto
            cv2.circle(image, (x_px, y_px), circle_radius, color, -1)
            
    # Dibujar las conexiones
    if connections:
        for connection in connections:
            start_idx, end_idx = connection
            if start_idx in pts and end_idx in pts:
                cv2.line(image, pts[start_idx], pts[end_idx], color, thickness)


def _dibujar_holistic_estandar(output_image: np.ndarray, result: Any) -> np.ndarray:
    """Dibuja holistic con estilos por defecto de MediaPipe (modo estándar)."""
    try:
        from mediapipe import solutions
    except ImportError:
        color = DEFAULT_LANDMARK_STYLE["color"]
        thick = DEFAULT_LANDMARK_STYLE["thickness"]
        rad = DEFAULT_LANDMARK_STYLE["circle_radius"]
        for attr, conn in [
            ('face_landmarks', FALLBACK_FACE_CONNECTIONS),
            ('pose_landmarks', FALLBACK_POSE_CONNECTIONS),
            ('left_hand_landmarks', FALLBACK_HAND_CONNECTIONS),
            ('right_hand_landmarks', FALLBACK_HAND_CONNECTIONS)
        ]:
            landmarks = getattr(result, attr, None)
            if landmarks:
                _draw_landmarks_opencv(output_image, landmarks, conn, color, thick, rad)
        return output_image

    face_landmarks = _normalizar_landmarks_para_dibujo(getattr(result, 'face_landmarks', None))
    if face_landmarks is not None:
        solutions.drawing_utils.draw_landmarks(
            image=output_image,
            landmark_list=face_landmarks,
            connections=solutions.face_mesh.FACEMESH_TESSELATION,
            landmark_drawing_spec=None,
            connection_drawing_spec=solutions.drawing_styles.get_default_face_mesh_tesselation_style(),
        )

    pose_landmarks = _normalizar_landmarks_para_dibujo(getattr(result, 'pose_landmarks', None))
    if pose_landmarks is not None:
        solutions.drawing_utils.draw_landmarks(
            image=output_image,
            landmark_list=pose_landmarks,
            connections=solutions.pose.POSE_CONNECTIONS,
            landmark_drawing_spec=solutions.drawing_styles.get_default_pose_landmarks_style(),
        )

    left_hand_landmarks = _normalizar_landmarks_para_dibujo(getattr(result, 'left_hand_landmarks', None))
    if left_hand_landmarks is not None:
        solutions.drawing_utils.draw_landmarks(
            image=output_image,
            landmark_list=left_hand_landmarks,
            connections=solutions.hands.HAND_CONNECTIONS,
            landmark_drawing_spec=solutions.drawing_styles.get_default_hand_landmarks_style(),
            connection_drawing_spec=solutions.drawing_styles.get_default_hand_connections_style(),
        )

    right_hand_landmarks = _normalizar_landmarks_para_dibujo(getattr(result, 'right_hand_landmarks', None))
    if right_hand_landmarks is not None:
        solutions.drawing_utils.draw_landmarks(
            image=output_image,
            landmark_list=right_hand_landmarks,
            connections=solutions.hands.HAND_CONNECTIONS,
            landmark_drawing_spec=solutions.drawing_styles.get_default_hand_landmarks_style(),
            connection_drawing_spec=solutions.drawing_styles.get_default_hand_connections_style(),
        )

    return output_image


def _dibujar_conexiones_extra_holistic(output_image: np.ndarray, result: Any) -> None:
    """Añade líneas manuales codo->muñeca para continuidad visual en modo híbrido."""
    pose_landmarks = getattr(result, 'pose_landmarks', None)
    if not pose_landmarks:
        return

    color = DEFAULT_CONNECTION_STYLE["color"]
    thickness = DEFAULT_CONNECTION_STYLE["thickness"]

    left_hand_landmarks = getattr(result, 'left_hand_landmarks', None)
    if left_hand_landmarks:
        pose_left_elbow = _obtener_landmark_por_indice(pose_landmarks, 13)
        left_hand_wrist = _obtener_landmark_por_indice(left_hand_landmarks, 0)
        if pose_left_elbow is not None and left_hand_wrist is not None:
            _conectar_puntos_manual(
                output_image,
                pose_left_elbow,
                left_hand_wrist,
                color,
                thickness,
            )

    right_hand_landmarks = getattr(result, 'right_hand_landmarks', None)
    if right_hand_landmarks:
        pose_right_elbow = _obtener_landmark_por_indice(pose_landmarks, 14)
        right_hand_wrist = _obtener_landmark_por_indice(right_hand_landmarks, 0)
        if pose_right_elbow is not None and right_hand_wrist is not None:
            _conectar_puntos_manual(
                output_image,
                pose_right_elbow,
                right_hand_wrist,
                color,
                thickness,
            )


def dibujar_frame(
    frame_bgr: np.ndarray,
    result: Any,
    modo: str,
    landmarks_only: bool,
    modelo: str,
    result_attr_map: Dict[str, Union[str, List[str]]],
    estilo_holistic: str = 'hibrido',
) -> np.ndarray:
    """
    Dibuja landmarks y conexiones sobre un frame.

    Nota: `modo` y `landmarks_only` se mantienen por compatibilidad con el
    flujo existente del proyecto.
    """
    _ = modo, landmarks_only

    output_image = np.copy(frame_bgr)
    modelo_base = _modelo_base(modelo)
    result_attrs = _normalizar_result_attrs(result_attr_map.get(modelo))
    if not result_attrs:
        return output_image

    # Holistic en estilo estándar (default MediaPipe).
    if modelo_base == 'holistic' and estilo_holistic == 'estandar':
        return _dibujar_holistic_estandar(output_image, result)

    try:
        from mediapipe import solutions
        drawing_spec = solutions.drawing_utils.DrawingSpec(**DEFAULT_LANDMARK_STYLE)
        connection_spec = solutions.drawing_utils.DrawingSpec(**DEFAULT_CONNECTION_STYLE)
        use_solutions = True
    except ImportError:
        use_solutions = False

    for attr_name in result_attrs:
        landmark_lists = getattr(result, attr_name, None)
        if landmark_lists is None:
            continue

        connections = _obtener_conexiones_por_atributo(
            modelo,
            attr_name,
            EXCLUDED_HOLISTIC_POSE_LANDMARKS,
        )

        for landmark_list in _iterar_landmark_lists(modelo, landmark_lists):
            if not landmark_list:
                continue

            # Fallback a OpenCV nativo
            if not use_solutions:
                if modelo_base == 'holistic' and 'pose' in attr_name:
                    _draw_landmarks_opencv(
                        image=output_image,
                        landmark_list=landmark_list,
                        connections=connections,
                        color=DEFAULT_CONNECTION_STYLE["color"],
                        thickness=DEFAULT_CONNECTION_STYLE["thickness"],
                        circle_radius=0
                    )
                else:
                    _draw_landmarks_opencv(
                        image=output_image,
                        landmark_list=landmark_list,
                        connections=connections,
                        color=DEFAULT_LANDMARK_STYLE["color"],
                        thickness=DEFAULT_LANDMARK_STYLE["thickness"],
                        circle_radius=DEFAULT_LANDMARK_STYLE["circle_radius"]
                    )
                continue

            # Modo clásico con solutions
            proto_landmarks = _to_proto_landmarks(landmark_list)

            # Holistic + pose (modo híbrido): sin puntos automáticos.
            if modelo_base == 'holistic' and 'pose' in attr_name:
                solutions.drawing_utils.draw_landmarks(
                    image=output_image,
                    landmark_list=proto_landmarks,
                    connections=connections,
                    landmark_drawing_spec=None,
                    connection_drawing_spec=connection_spec,
                )
            else:
                solutions.drawing_utils.draw_landmarks(
                    image=output_image,
                    landmark_list=proto_landmarks,
                    connections=connections,
                    landmark_drawing_spec=drawing_spec,
                    connection_drawing_spec=connection_spec,
                )

    # Conexiones extra solo en holistic para el estilo personalizado.
    if modelo_base == 'holistic':
        _dibujar_conexiones_extra_holistic(output_image, result)

    return output_image