"""
Módulo para filtrar CSV y DataFrame de landmarks de MediaPipe usando un flujo
centralizado de parseo y una interfaz opcional de ejecución directa.

Características principales:
- Entrada flexible: DataFrame o ruta a CSV.
- Salida flexible: devolver DataFrame, guardar CSV o ambas.
- Filtrado por frames, modelos, keypoints, ejes y áreas anatómicas.
- Filtros por ejes y tipos de landmark globales o por modelo, con soporte para
    combinaciones como `face:x,y,z`, `pose:x,y` y `hands:x,z`, o
    `face:world,normalized`, `pose:world` y `hands:world`.
- Parseo de columnas delegado en Utils.LandmarkParsing para evitar lógica local
  duplicada y soportar nombres temporales flexibles.
- Optimización de memoria: Chunking para I/O escalonado mediante `usecols`.
- Procesamiento concurrente: Paralelización en el parseo de metadatos de columnas.
- Ejecución directa del módulo con selección de archivo y parámetros mediante
  Utils.DynamicUIInput, sin implementar CLI.

Ejemplos de uso:
- Mantener todos los ejes de face, solo `x` y `y` en pose, y `x`, `y`, `z` en hands:
    `keep_axes={"face": ["x", "y", "z"], "pose": ["x", "y"], "hands": ["x", "y", "z"]}`
- Mantener solo landmarks world en face y hands, pero world + normalized en pose:
    `keep_landmark_types={"face": ["world"], "pose": ["world", "normalized"], "hands": ["world"]}`
- Mantener wrists y dedos clave solo en hands, y todo face/pose compatible:
    `keep_models=["face", "pose", "hands"]` junto con filtros por modelo en keypoints o áreas.
"""

from __future__ import annotations

import concurrent.futures
import math
import os
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union
import pandas as pd

try:
    from Utils.DynamicUIInput import DynamicUIInput, UIArgument
    from Utils.LandmarkParsing import LandmarkParsing, ParsedLandmarkColumn
except ModuleNotFoundError:
    import sys

    PROJECT_ROOT = Path(__file__).resolve().parents[1]
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    from Utils.DynamicUIInput import DynamicUIInput, UIArgument
    from Utils.LandmarkParsing import LandmarkParsing, ParsedLandmarkColumn


DEFAULT_OUTPUT_SUFFIX = "_filtrado"
UI_FILE_TYPES = [("Archivos CSV", "*.csv"), ("Todos los archivos", "*.*")]

_HAND_MODEL_FAMILY = {"hands", "left_hand", "right_hand"}
_GLOBAL_SCOPE_KEYS = {"*", "all"}
_VALID_AXIS_VALUES = {"x", "y", "z"}
_VALID_LANDMARK_TYPE_VALUES = {"world", "normalized"}


POSE_LANDMARKS = [
    "nose",
    "left_eye_inner",
    "left_eye",
    "left_eye_outer",
    "right_eye_inner",
    "right_eye",
    "right_eye_outer",
    "left_ear",
    "right_ear",
    "mouth_left",
    "mouth_right",
    "left_shoulder",
    "right_shoulder",
    "left_elbow",
    "right_elbow",
    "left_wrist",
    "right_wrist",
    "left_pinky",
    "right_pinky",
    "left_index",
    "right_index",
    "left_thumb",
    "right_thumb",
    "left_hip",
    "right_hip",
    "left_knee",
    "right_knee",
    "left_ankle",
    "right_ankle",
    "left_heel",
    "right_heel",
    "left_foot_index",
    "right_foot_index",
]


HAND_LANDMARKS = [
    "wrist",
    "thumb_cmc",
    "thumb_mcp",
    "thumb_ip",
    "thumb_tip",
    "index_finger_mcp",
    "index_finger_pip",
    "index_finger_dip",
    "index_finger_tip",
    "middle_finger_mcp",
    "middle_finger_pip",
    "middle_finger_dip",
    "middle_finger_tip",
    "ring_finger_mcp",
    "ring_finger_pip",
    "ring_finger_dip",
    "ring_finger_tip",
    "pinky_mcp",
    "pinky_pip",
    "pinky_dip",
    "pinky_tip",
]


FACE_AREA_MAP = {
    "lips": {
        61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 185, 40, 39, 37, 0,
        267, 269, 270, 409, 78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308,
        191, 80, 81, 82, 13, 312, 311, 310, 415,
    },
    "left_eye": {263, 249, 390, 373, 374, 380, 381, 382, 362, 466, 388, 387, 386, 385, 384, 398},
    "right_eye": {33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246},
    "left_eyebrow": {276, 283, 282, 295, 285, 300, 293, 334, 296, 336},
    "right_eyebrow": {46, 53, 52, 65, 55, 70, 63, 105, 66, 107},
    "face_oval": {
        10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365,
        379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93,
        234, 127, 162, 21, 54, 103, 67, 109,
    },
    "left_iris": {474, 475, 476, 477},
    "right_iris": {469, 470, 471, 472},
    "nose": {1, 2, 4, 5, 6, 19, 45, 48, 64, 94, 97, 98, 115, 168, 195, 197, 275, 326, 327, 344},
}


POSE_AREA_MAP = {
    "head": {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10},
    "torso": {11, 12, 23, 24},
    "left_arm": {11, 13, 15, 17, 19, 21},
    "right_arm": {12, 14, 16, 18, 20, 22},
    "left_leg": {23, 25, 27, 29, 31},
    "right_leg": {24, 26, 28, 30, 32},
}


HAND_AREA_MAP = {
    "wrist": {0},
    "thumb": {1, 2, 3, 4},
    "index": {5, 6, 7, 8},
    "middle": {9, 10, 11, 12},
    "ring": {13, 14, 15, 16},
    "pinky": {17, 18, 19, 20},
    "palm": {0, 1, 2, 5, 9, 13, 17},
}


AREA_ALIASES = {
    "labios": "lips",
    "ojo_izquierdo": "left_eye",
    "ojo_derecho": "right_eye",
    "ceja_izquierda": "left_eyebrow",
    "ceja_derecha": "right_eyebrow",
    "ovalo_cara": "face_oval",
    "iris_izquierdo": "left_iris",
    "iris_derecho": "right_iris",
    "nariz": "nose",
    "cabeza": "head",
    "torso": "torso",
    "brazo_izquierdo": "left_arm",
    "brazo_derecho": "right_arm",
    "pierna_izquierda": "left_leg",
    "pierna_derecha": "right_leg",
    "pulgar": "thumb",
    "indice": "index",
    "medio": "middle",
    "anular": "ring",
    "menique": "pinky",
    "palma": "palm",
    "muneca": "wrist",
}


MODEL_ALIASES = {
    "face": "face",
    "cara": "face",
    "pose": "pose",
    "cuerpo": "pose",
    "left_hand": "left_hand",
    "left": "left_hand",
    "mano_izquierda": "left_hand",
    "right_hand": "right_hand",
    "right": "right_hand",
    "mano_derecha": "right_hand",
    "hands": "hands",
    "hand": "hands",
    "mano": "hands",
    "manos": "hands",
}


@dataclass(frozen=True, slots=True)
class LandmarkColumn:
    column: str
    frame: int
    model: str
    kp: int
    axis: str
    landmark_type: Optional[str]


def normalize_model(model: str) -> str:
    key = model.strip().lower()
    return MODEL_ALIASES.get(key, key)


def normalize_area(area: str) -> str:
    key = area.strip().lower()
    return AREA_ALIASES.get(key, key)


def _expand_model_filter_targets(model: str) -> Set[str]:
    normalized_model = normalize_model(model)
    if normalized_model == "hands":
        return {"hands", "left_hand", "right_hand"}
    return {normalized_model}


def _normalize_axis_token(value: str) -> str:
    axis = str(value).strip().lower()
    if axis not in _VALID_AXIS_VALUES:
        raise ValueError(f"Eje inválido: '{value}'. Valores válidos: x, y, z")
    return axis


def _normalize_landmark_type_token(value: str) -> str:
    landmark_type = str(value).strip().lower()
    if landmark_type not in _VALID_LANDMARK_TYPE_VALUES:
        raise ValueError(
            f"Tipo de landmark inválido: '{value}'. Valores válidos: world, normalized"
        )
    return landmark_type


def _normalize_token_collection(
    raw_values: Union[str, Iterable[object]],
    normalizer: Callable[[str], str],
    allowed_values: Optional[Set[str]] = None,
) -> Set[str]:
    normalized_values: Set[str] = set()
    for raw_value in _coerce_text_tokens(raw_values):
        text = str(raw_value).strip()
        if not text:
            continue

        normalized_value = normalizer(text)
        if allowed_values is not None and normalized_value not in allowed_values:
            raise ValueError(
                f"Valor inválido: '{normalized_value}'. Valores válidos: {', '.join(sorted(allowed_values))}"
            )
        normalized_values.add(normalized_value)

    return normalized_values


def _collect_scoped_values(
    global_values: Optional[Set[str]],
    scoped_values: Dict[str, Set[str]],
    model: str,
) -> Optional[Set[str]]:
    merged_values: Set[str] = set(global_values or ())
    if scoped_values:
        merged_values.update(scoped_values.get(model, set()))
    return merged_values or None


def _coerce_text_tokens(values: Union[str, Iterable[object]]) -> List[str]:
    if isinstance(values, str):
        return _parse_text_tokens(values)

    tokens: List[str] = []
    for raw_value in values:
        tokens.extend(_parse_text_tokens(raw_value))
    return tokens


def _resolve_scoped_filter_values(
    values: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]],
    *,
    normalizer: Callable[[str], str],
    allowed_values: Set[str],
) -> Tuple[Optional[Set[str]], Dict[str, Set[str]]]:
    if values is None:
        return None, {}

    global_values: Set[str] = set()
    scoped_values: Dict[str, Set[str]] = {}

    if isinstance(values, dict):
        for model_key, raw_items in values.items():
            normalized_items = _normalize_token_collection(raw_items, normalizer, allowed_values)
            if not normalized_items:
                continue

            normalized_model = normalize_model(str(model_key))
            if normalized_model in _GLOBAL_SCOPE_KEYS:
                global_values.update(normalized_items)
                continue

            for target_model in _expand_model_filter_targets(normalized_model):
                scoped_values.setdefault(target_model, set()).update(normalized_items)

        return global_values or None, scoped_values

    normalized_values = _normalize_token_collection(
        _coerce_text_tokens(values),
        normalizer,
        allowed_values,
    )
    return normalized_values or None, {}


def _is_landmark_column(parsed: ParsedLandmarkColumn) -> bool:
    flexible = parsed.flexible
    if flexible is None or parsed.frame_idx is None or parsed.axis is None:
        return False
    return flexible.kp is not None


def _split_list_ranges(total_items: int, n_jobs: int) -> List[Tuple[int, int]]:
    if total_items == 0:
        return []
    workers = (os.cpu_count() or 1) if n_jobs == -1 else max(1, int(n_jobs))
    workers = min(workers, total_items)
    chunk = int(math.ceil(total_items / workers))
    ranges = []
    start = 0
    while start < total_items:
        end = min(total_items, start + chunk)
        ranges.append((start, end))
        start = end
    return ranges


def _parse_columns_chunk(raw_columns_chunk: List[str]) -> Tuple[List[str], List[LandmarkColumn]]:
    parsed_columns = LandmarkParsing.parse_columns_metadata(raw_columns_chunk, strict=False)
    base_columns: List[str] = []
    landmark_columns: List[LandmarkColumn] = []

    for column, parsed in zip(raw_columns_chunk, parsed_columns):
        if not _is_landmark_column(parsed):
            base_columns.append(column)
            continue

        flexible = parsed.flexible
        landmark_columns.append(
            LandmarkColumn(
                column=column,
                frame=int(flexible.frame),
                model=normalize_model(parsed.model),
                kp=int(flexible.kp),
                axis=flexible.axis.lower(),
                landmark_type=parsed.landmark_type,
            )
        )
    return base_columns, landmark_columns


def parse_columns(columns: Iterable[object], n_jobs: int = 1) -> Tuple[List[str], List[LandmarkColumn]]:
    raw_columns = [str(column) for column in columns]
    total_cols = len(raw_columns)

    if n_jobs == 1 or total_cols < 1000:
        return _parse_columns_chunk(raw_columns)

    ranges = _split_list_ranges(total_cols, n_jobs)
    workers = min(len(ranges), (os.cpu_count() or 1) if n_jobs == -1 else max(1, int(n_jobs)))

    base_columns_agg: List[str] = []
    landmark_columns_agg: List[LandmarkColumn] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_parse_columns_chunk, raw_columns[s:e]): (s, e)
            for s, e in ranges
        }
        
        unordered_results = []
        for future in concurrent.futures.as_completed(futures):
            start_idx, _ = futures[future]
            unordered_results.append((start_idx, future.result()))

        unordered_results.sort(key=lambda x: x[0])
        for _, (base_chunk, landmark_chunk) in unordered_results:
            base_columns_agg.extend(base_chunk)
            landmark_columns_agg.extend(landmark_chunk)

    return base_columns_agg, landmark_columns_agg


def parse_int_tokens(text: str) -> Set[int]:
    result: Set[int] = set()
    for token in [x.strip() for x in str(text).split(",") if x.strip()]:
        if "-" in token:
            parts = token.split("-", maxsplit=1)
            start = int(parts[0])
            end = int(parts[1])
            if end < start:
                start, end = end, start
            result.update(range(start, end + 1))
        else:
            result.add(int(token))
    return result


def _normalize_model_set(values: Optional[Iterable[str]]) -> Optional[Set[str]]:
    if values is None:
        return None

    normalized_models: Set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text:
            continue
        normalized_models.update(_expand_model_filter_targets(normalize_model(text)))

    return normalized_models or None


def _normalize_axis_set(values: Optional[Iterable[str]]) -> Optional[Set[str]]:
    if values is None:
        return None

    normalized_axes = _normalize_token_collection(values, _normalize_axis_token, _VALID_AXIS_VALUES)
    return normalized_axes or None


def _normalize_landmark_type_set(values: Optional[Iterable[str]]) -> Optional[Set[str]]:
    if values is None:
        return None

    normalized_types = _normalize_token_collection(
        values,
        _normalize_landmark_type_token,
        _VALID_LANDMARK_TYPE_VALUES,
    )
    return normalized_types or None


def _parse_optional_scoped_filter(
    text: str,
    *,
    normalizer: Callable[[str], str],
    allowed_values: Set[str],
) -> Optional[Union[Set[str], Dict[str, Set[str]]]]:
    cleaned = str(text).strip()
    if not cleaned:
        return None

    global_values: Set[str] = set()
    scoped_values: Dict[str, Set[str]] = {}

    for block in [part.strip() for part in cleaned.replace("\n", ";").split(";") if part.strip()]:
        if ":" not in block:
            global_values.update(
                _normalize_token_collection(_parse_text_tokens(block), normalizer, allowed_values)
            )
            continue

        model_text, values_text = block.split(":", maxsplit=1)
        normalized_model = normalize_model(model_text)
        parsed_values = _normalize_token_collection(_parse_text_tokens(values_text), normalizer, allowed_values)
        if not parsed_values:
            raise ValueError(f"El bloque '{block}' no contiene valores válidos.")

        if normalized_model in _GLOBAL_SCOPE_KEYS:
            global_values.update(parsed_values)
            continue

        for target_model in _expand_model_filter_targets(normalized_model):
            scoped_values.setdefault(target_model, set()).update(parsed_values)

    if scoped_values:
        if global_values:
            scoped_values.setdefault("*", set()).update(global_values)
        return scoped_values

    return global_values or None


def landmark_name_to_index(model: str, name: str) -> Optional[int]:
    key = name.strip().lower()
    normalized_model = normalize_model(model)
    if normalized_model == "pose":
        mapping = {landmark_name: idx for idx, landmark_name in enumerate(POSE_LANDMARKS)}
        return mapping.get(key)
    if normalized_model in _HAND_MODEL_FAMILY:
        mapping = {landmark_name: idx for idx, landmark_name in enumerate(HAND_LANDMARKS)}
        return mapping.get(key)
    return None


def get_area_map_for_model(model: str) -> Dict[str, Set[int]]:
    normalized_model = normalize_model(model)
    if normalized_model == "face":
        return FACE_AREA_MAP
    if normalized_model == "pose":
        return POSE_AREA_MAP
    if normalized_model in _HAND_MODEL_FAMILY:
        return HAND_AREA_MAP
    return {}


def resolve_keypoints(model: str, raw_items: Iterable[Union[str, int]]) -> Set[int]:
    resolved_keypoints: Set[int] = set()
    numeric_ranges: List[str] = []

    for item in raw_items:
        if isinstance(item, int):
            resolved_keypoints.add(item)
            continue

        text_item = str(item).strip()
        if not text_item:
            continue

        try:
            if "," in text_item or "-" in text_item:
                _ = parse_int_tokens(text_item)
                numeric_ranges.append(text_item)
                continue
            resolved_keypoints.add(int(text_item))
            continue
        except ValueError:
            pass

        idx = landmark_name_to_index(model, text_item)
        if idx is not None:
            resolved_keypoints.add(idx)
            continue

        raise ValueError(
            f"No se reconoce '{text_item}' para modelo '{model}'. "
            "Usa índice KP o nombre MediaPipe válido."
        )

    for numeric_range in numeric_ranges:
        resolved_keypoints.update(parse_int_tokens(numeric_range))

    return resolved_keypoints


def resolve_areas(model: str, raw_areas: Set[str]) -> Set[int]:
    area_map = get_area_map_for_model(model)
    if not area_map:
        raise ValueError(f"El modelo '{model}' no tiene áreas predefinidas.")

    selected: Set[int] = set()
    for area in raw_areas:
        canonical = normalize_area(area)
        if canonical not in area_map:
            available = ", ".join(sorted(area_map.keys()))
            raise ValueError(f"Área '{area}' no existe para '{model}'. Disponibles: {available}")
        selected.update(area_map[canonical])
    return selected


def _resolve_keypoint_map(raw_map: Optional[Dict[str, Iterable[Union[str, int]]]]) -> Dict[str, Set[int]]:
    if not raw_map:
        return {}

    result: Dict[str, Set[int]] = {}
    for model, items in raw_map.items():
        normalized_model = normalize_model(model)
        if isinstance(items, str):
            token_list = [items]
        else:
            token_list = list(items)
        resolved_keypoints = resolve_keypoints(normalized_model, token_list)
        for target_model in _expand_model_filter_targets(normalized_model):
            result.setdefault(target_model, set()).update(resolved_keypoints)
    return result


def _resolve_area_map(raw_map: Optional[Dict[str, Iterable[str]]]) -> Dict[str, Set[int]]:
    if not raw_map:
        return {}

    result: Dict[str, Set[int]] = {}
    for model, items in raw_map.items():
        normalized_model = normalize_model(model)
        if isinstance(items, str):
            token_list = [items]
        else:
            token_list = list(items)

        resolved_areas = resolve_areas(normalized_model, set(token_list))
        for target_model in _expand_model_filter_targets(normalized_model):
            result.setdefault(target_model, set()).update(resolved_areas)
    return result


def filter_columns(
    base_columns: List[str],
    landmark_columns: List[LandmarkColumn],
    remove_frames: Optional[Set[int]],
    keep_frames: Optional[Set[int]],
    remove_even_frames: bool,
    remove_odd_frames: bool,
    remove_models: Optional[Set[str]],
    keep_models: Optional[Set[str]],
    remove_keypoints: Dict[str, Set[int]],
    keep_keypoints: Dict[str, Set[int]],
    remove_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]],
    keep_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]],
    remove_areas: Dict[str, Set[int]],
    keep_areas: Dict[str, Set[int]],
    remove_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    keep_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
) -> List[str]:
    if remove_even_frames and remove_odd_frames:
        raise ValueError("No se puede eliminar frames pares e impares al mismo tiempo.")

    remove_axes_global, remove_axes_by_model = _resolve_scoped_filter_values(
        remove_axes,
        normalizer=_normalize_axis_token,
        allowed_values=_VALID_AXIS_VALUES,
    )
    keep_axes_global, keep_axes_by_model = _resolve_scoped_filter_values(
        keep_axes,
        normalizer=_normalize_axis_token,
        allowed_values=_VALID_AXIS_VALUES,
    )
    remove_landmark_types_global, remove_landmark_types_by_model = _resolve_scoped_filter_values(
        remove_landmark_types,
        normalizer=_normalize_landmark_type_token,
        allowed_values=_VALID_LANDMARK_TYPE_VALUES,
    )
    keep_landmark_types_global, keep_landmark_types_by_model = _resolve_scoped_filter_values(
        keep_landmark_types,
        normalizer=_normalize_landmark_type_token,
        allowed_values=_VALID_LANDMARK_TYPE_VALUES,
    )

    output = list(base_columns)
    for info in landmark_columns:
        keep = True

        if remove_even_frames and info.frame % 2 == 0:
            keep = False
        if keep and remove_odd_frames and info.frame % 2 != 0:
            keep = False

        if remove_frames and info.frame in remove_frames:
            keep = False
        if keep and keep_frames is not None and info.frame not in keep_frames:
            keep = False

        if keep and remove_models and info.model in remove_models:
            keep = False
        if keep and keep_models is not None and info.model not in keep_models:
            keep = False

        model_remove_keypoints = remove_keypoints.get(info.model)
        if keep and model_remove_keypoints and info.kp in model_remove_keypoints:
            keep = False

        model_keep_keypoints = keep_keypoints.get(info.model)
        if keep and model_keep_keypoints is not None and info.kp not in model_keep_keypoints:
            keep = False

        model_remove_areas = remove_areas.get(info.model)
        if keep and model_remove_areas and info.kp in model_remove_areas:
            keep = False

        model_keep_areas = keep_areas.get(info.model)
        if keep and model_keep_areas is not None and info.kp not in model_keep_areas:
            keep = False

        model_remove_axes = _collect_scoped_values(remove_axes_global, remove_axes_by_model, info.model)
        if keep and model_remove_axes and info.axis in model_remove_axes:
            keep = False

        model_keep_axes = _collect_scoped_values(keep_axes_global, keep_axes_by_model, info.model)
        if keep and model_keep_axes is not None and info.axis not in model_keep_axes:
            keep = False

        model_remove_landmark_types = _collect_scoped_values(
            remove_landmark_types_global,
            remove_landmark_types_by_model,
            info.model,
        )
        if keep and model_remove_landmark_types and (
            info.landmark_type is not None and info.landmark_type in model_remove_landmark_types
        ):
            keep = False

        model_keep_landmark_types = _collect_scoped_values(
            keep_landmark_types_global,
            keep_landmark_types_by_model,
            info.model,
        )
        if keep and model_keep_landmark_types is not None:
            if info.landmark_type is None or info.landmark_type not in model_keep_landmark_types:
                keep = False

        if keep:
            output.append(info.column)
    return output


def _build_frame_reindex_map(
    landmark_columns: List[LandmarkColumn],
    keep_columns: Iterable[str],
    reindex_frames_continuous: bool,
) -> Dict[int, int]:
    if not reindex_frames_continuous:
        return {}

    keep_column_set = set(keep_columns)
    remaining_frames = sorted({info.frame for info in landmark_columns if info.column in keep_column_set})
    return {old_frame: new_frame for new_frame, old_frame in enumerate(remaining_frames)}


def _build_landmark_column_rename_map(
    landmark_columns: List[LandmarkColumn],
    keep_columns: Iterable[str],
    frame_reindex_map: Dict[int, int],
) -> Dict[str, str]:
    if not frame_reindex_map:
        return {}

    keep_column_set = set(keep_columns)
    rename_map: Dict[str, str] = {}
    for info in landmark_columns:
        if info.column not in keep_column_set:
            continue

        target_frame = frame_reindex_map.get(info.frame)
        if target_frame is None or target_frame == info.frame:
            continue

        rename_map[info.column] = LandmarkParsing.rename_temporal_column_to_target_index(
            info.column,
            target_frame,
        )

    return rename_map


def print_reference(model: str) -> None:
    model = normalize_model(model)
    if model == "pose":
        print("Landmarks pose:")
        for idx, name in enumerate(POSE_LANDMARKS):
            print(f"  {idx}: {name}")
        print("\nÁreas pose:")
        for area_name in sorted(POSE_AREA_MAP):
            print(f"  {area_name}")
        return

    if model in {"left_hand", "right_hand", "hands"}:
        title = "hands" if model == "hands" else model
        print(f"Landmarks {title}:")
        for idx, name in enumerate(HAND_LANDMARKS):
            print(f"  {idx}: {name}")
        print(f"\nÁreas {title}:")
        for area_name in sorted(HAND_AREA_MAP):
            print(f"  {area_name}")
        if model == "hands":
            print("\nNota: 'hands' aplica a left_hand y right_hand.")
        return

    if model == "face":
        print("Modelo face: MediaPipe Face Mesh usa índices KP (0..467) para landmarks individuales.")
        print("Áreas face disponibles:")
        for area_name in sorted(FACE_AREA_MAP):
            print(f"  {area_name}")
        return

    raise ValueError(f"Modelo no reconocido: {model}")


def filtrar_landmarks_dataframe(
    df: pd.DataFrame,
    *,
    remove_frames: Optional[Set[int]] = None,
    keep_frames: Optional[Set[int]] = None,
    remove_even_frames: bool = False,
    remove_odd_frames: bool = False,
    reindex_frames_continuous: bool = False,
    remove_models: Optional[Iterable[str]] = None,
    keep_models: Optional[Iterable[str]] = None,
    remove_keypoints: Optional[Dict[str, Iterable[Union[str, int]]]] = None,
    keep_keypoints: Optional[Dict[str, Iterable[Union[str, int]]]] = None,
    remove_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    keep_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    remove_areas: Optional[Dict[str, Iterable[str]]] = None,
    keep_areas: Optional[Dict[str, Iterable[str]]] = None,
    remove_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    keep_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    n_jobs: int = 1,
) -> pd.DataFrame:
    base_columns, landmark_columns = parse_columns(df.columns, n_jobs=n_jobs)

    keep_columns = filter_columns(
        base_columns=base_columns,
        landmark_columns=landmark_columns,
        remove_frames=remove_frames,
        keep_frames=keep_frames,
        remove_even_frames=remove_even_frames,
        remove_odd_frames=remove_odd_frames,
        remove_models=_normalize_model_set(remove_models),
        keep_models=_normalize_model_set(keep_models),
        remove_keypoints=_resolve_keypoint_map(remove_keypoints),
        keep_keypoints=_resolve_keypoint_map(keep_keypoints),
        remove_axes=remove_axes,
        keep_axes=keep_axes,
        remove_areas=_resolve_area_map(remove_areas),
        keep_areas=_resolve_area_map(keep_areas),
        remove_landmark_types=remove_landmark_types,
        keep_landmark_types=keep_landmark_types,
    )
    frame_reindex_map = _build_frame_reindex_map(
        landmark_columns=landmark_columns,
        keep_columns=keep_columns,
        reindex_frames_continuous=reindex_frames_continuous,
    )
    rename_map = _build_landmark_column_rename_map(
        landmark_columns=landmark_columns,
        keep_columns=keep_columns,
        frame_reindex_map=frame_reindex_map,
    )

    filtered_df = df[keep_columns].copy()
    if rename_map:
        filtered_df = filtered_df.rename(columns=rename_map)

    return filtered_df


def filtrar_landmarks(
    input_data: Union[pd.DataFrame, str],
    *,
    output_csv: Optional[str] = None,
    return_dataframe: bool = True,
    remove_frames: Optional[Set[int]] = None,
    keep_frames: Optional[Set[int]] = None,
    remove_even_frames: bool = False,
    remove_odd_frames: bool = False,
    reindex_frames_continuous: bool = False,
    remove_models: Optional[Iterable[str]] = None,
    keep_models: Optional[Iterable[str]] = None,
    remove_keypoints: Optional[Dict[str, Iterable[Union[str, int]]]] = None,
    keep_keypoints: Optional[Dict[str, Iterable[Union[str, int]]]] = None,
    remove_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    keep_axes: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    remove_areas: Optional[Dict[str, Iterable[str]]] = None,
    keep_areas: Optional[Dict[str, Iterable[str]]] = None,
    remove_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    keep_landmark_types: Optional[Union[Iterable[str], Dict[str, Iterable[str]], str]] = None,
    n_jobs: int = 1,
    csv__read_chunk_rows: int = 10000,
) -> Optional[pd.DataFrame]:
    """
    Filtra landmarks aplicando chunking para escritura concurrente en disco 
    y paralelización opcional en el parseo de columnas.

    Los filtros de ejes y tipos de landmark pueden expresarse de forma global
    o por modelo. Por ejemplo: `face:x,y,z;pose:x,y;hands:x,z` o
    `face:world,normalized;pose:world;hands:world`.

    La clave `hands` se aplica a `left_hand` y `right_hand`.
    """
    
    if isinstance(input_data, pd.DataFrame):
        filtered_df = filtrar_landmarks_dataframe(
            input_data,
            remove_frames=remove_frames,
            keep_frames=keep_frames,
            remove_even_frames=remove_even_frames,
            remove_odd_frames=remove_odd_frames,
            reindex_frames_continuous=reindex_frames_continuous,
            remove_models=remove_models,
            keep_models=keep_models,
            remove_keypoints=remove_keypoints,
            keep_keypoints=keep_keypoints,
            remove_axes=remove_axes,
            keep_axes=keep_axes,
            remove_areas=remove_areas,
            keep_areas=keep_areas,
            remove_landmark_types=remove_landmark_types,
            keep_landmark_types=keep_landmark_types,
            n_jobs=n_jobs,
        )
        if output_csv:
            filtered_df.to_csv(output_csv, index=False)
        return filtered_df if return_dataframe else None

    if not isinstance(input_data, str):
        raise TypeError("input_data debe ser un pandas.DataFrame o una ruta CSV (str)")

    header_df = pd.read_csv(input_data, nrows=0)
    base_columns, landmark_columns = parse_columns(header_df.columns, n_jobs=n_jobs)

    keep_columns = filter_columns(
        base_columns=base_columns,
        landmark_columns=landmark_columns,
        remove_frames=remove_frames,
        keep_frames=keep_frames,
        remove_even_frames=remove_even_frames,
        remove_odd_frames=remove_odd_frames,
        remove_models=_normalize_model_set(remove_models),
        keep_models=_normalize_model_set(keep_models),
        remove_keypoints=_resolve_keypoint_map(remove_keypoints),
        keep_keypoints=_resolve_keypoint_map(keep_keypoints),
        remove_axes=_normalize_axis_set(remove_axes),
        keep_axes=_normalize_axis_set(keep_axes),
        remove_areas=_resolve_area_map(remove_areas),
        keep_areas=_resolve_area_map(keep_areas),
        remove_landmark_types=_normalize_landmark_type_set(remove_landmark_types),
        keep_landmark_types=_normalize_landmark_type_set(keep_landmark_types),
    )

    frame_reindex_map = _build_frame_reindex_map(
        landmark_columns=landmark_columns,
        keep_columns=keep_columns,
        reindex_frames_continuous=reindex_frames_continuous,
    )
    rename_map = _build_landmark_column_rename_map(
        landmark_columns=landmark_columns,
        keep_columns=keep_columns,
        frame_reindex_map=frame_reindex_map,
    )

    # CASO 1: Solo quiere el DataFrame (Máxima velocidad, sin chunks innecesarios)
    if return_dataframe and not output_csv:
        result_df = pd.read_csv(input_data, usecols=keep_columns)
        if rename_map:
            result_df = result_df.rename(columns=rename_map)
        return result_df

    # CASO 2: Quiere el CSV (con o sin el DataFrame) -> Usamos chunks para proteger la RAM
    result_df_chunks = [] if return_dataframe else None
    
    first_chunk = True
    for chunk_df in pd.read_csv(input_data, usecols=keep_columns, chunksize=csv__read_chunk_rows):
        if rename_map:
            chunk_df = chunk_df.rename(columns=rename_map)
            
        if output_csv:
            mode = 'w' if first_chunk else 'a'
            chunk_df.to_csv(output_csv, mode=mode, header=first_chunk, index=False)
            first_chunk = False
            
        if return_dataframe:
            result_df_chunks.append(chunk_df)

    if return_dataframe:
        return pd.concat(result_df_chunks, ignore_index=True) if result_df_chunks else pd.DataFrame()
    
    return None


def filtrar_landmarks_csv(
    input_csv: str, output_csv: str, return_dataframe: bool = True, **kwargs: Any
) -> Optional[pd.DataFrame]:
    return filtrar_landmarks(
        input_data=input_csv,
        output_csv=output_csv,
        return_dataframe=return_dataframe,
        **kwargs,
    )


def _parse_text_tokens(text: str) -> List[str]:
    normalized_text = str(text).replace("\n", ",")
    return [token.strip() for token in normalized_text.split(",") if token.strip()]


def _parse_optional_int_set(text: str) -> Optional[Set[int]]:
    cleaned = str(text).strip()
    if not cleaned:
        return None
    return parse_int_tokens(cleaned)


def _parse_optional_text_set(text: str) -> Optional[Set[str]]:
    tokens = _parse_text_tokens(text)
    return set(tokens) if tokens else None


def _parse_optional_scoped_text(
    text: str,
    *,
    normalizer: Callable[[str], str],
    allowed_values: Set[str],
) -> Optional[Union[Set[str], Dict[str, Set[str]]]]:
    return _parse_optional_scoped_filter(
        text,
        normalizer=normalizer,
        allowed_values=allowed_values,
    )


def _parse_bool_value(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default

    if isinstance(value, bool):
        return value

    text = str(value).strip().lower()
    if not text:
        return default

    true_values = {"1", "true", "t", "si", "sí", "s", "yes", "y"}
    false_values = {"0", "false", "f", "no", "n"}
    if text in true_values:
        return True
    if text in false_values:
        return False

    raise ValueError(f"No se reconoce valor booleano: '{value}'")


def _parse_optional_model_mapping(text: str) -> Optional[Dict[str, Set[str]]]:
    cleaned = str(text).strip()
    if not cleaned:
        return None

    mapping: Dict[str, Set[str]] = {}
    for block in [part.strip() for part in cleaned.replace("\n", ";").split(";") if part.strip()]:
        if ":" not in block:
            raise ValueError(
                "Formato inválido. Usa 'modelo:valor1,valor2;otro_modelo:valor3'."
            )

        model_text, values_text = block.split(":", maxsplit=1)
        normalized_model = normalize_model(model_text)
        values = _parse_text_tokens(values_text)
        if not values:
            raise ValueError(f"El bloque '{block}' no contiene valores.")
        mapping.setdefault(normalized_model, set()).update(values)

    return mapping or None


def _build_output_csv_path(input_csv: str, suffix: str = DEFAULT_OUTPUT_SUFFIX) -> str:
    input_path = Path(input_csv)
    normalized_suffix = str(suffix).strip() or DEFAULT_OUTPUT_SUFFIX
    return str(input_path.with_name(f"{input_path.stem}{normalized_suffix}{input_path.suffix}"))


def _build_ui_arguments() -> List[UIArgument]:
    return [
        UIArgument("output_suffix", "Sufijo de salida:", str, DEFAULT_OUTPUT_SUFFIX),
        UIArgument("remove_frames", "Frames a eliminar:", str, ""),
        UIArgument("keep_frames", "Frames a conservar:", str, ""),
        UIArgument("remove_even_frames", "Eliminar frames pares (true/false):", str, "false"),
        UIArgument("remove_odd_frames", "Eliminar frames impares (true/false):", str, "false"),
        UIArgument("reindex_frames_continuous", "Renombrar frames continuos desde 0 (true/false):", str, "false"),
        UIArgument("remove_models", "Modelos a eliminar:", str, ""),
        UIArgument("keep_models", "Modelos a conservar:", str, ""),
        UIArgument("remove_axes", "Ejes a eliminar (global o modelo:ejes;...):", str, ""),
        UIArgument("keep_axes", "Ejes a conservar (global o modelo:ejes;...):", str, ""),
        UIArgument("remove_keypoints", "KP a eliminar:", str, ""),
        UIArgument("keep_keypoints", "KP a conservar:", str, ""),
        UIArgument("remove_areas", "Áreas a eliminar:", str, ""),
        UIArgument("keep_areas", "Áreas a conservar:", str, ""),
        UIArgument("remove_landmark_types", "Tipos landmark a eliminar (global o modelo:world,normalized;...):", str, ""),
        UIArgument("keep_landmark_types", "Tipos landmark a conservar (global o modelo:world,normalized;...):", str, ""),
        UIArgument("n_jobs", "Hilos para parseo (-1 = auto):", int, 1),
        UIArgument("csv__read_chunk_rows", "Filas a leer al mismo tiempo:", int, 10000),
    ]


def _build_filter_kwargs_from_ui(raw_params: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "remove_frames": _parse_optional_int_set(raw_params.get("remove_frames", "")),
        "keep_frames": _parse_optional_int_set(raw_params.get("keep_frames", "")),
        "remove_even_frames": _parse_bool_value(raw_params.get("remove_even_frames", "false"), default=False),
        "remove_odd_frames": _parse_bool_value(raw_params.get("remove_odd_frames", "false"), default=False),
        "reindex_frames_continuous": _parse_bool_value(raw_params.get("reindex_frames_continuous", "false"), default=False),
        "remove_models": _parse_optional_text_set(raw_params.get("remove_models", "")),
        "keep_models": _parse_optional_text_set(raw_params.get("keep_models", "")),
        "remove_axes": _parse_optional_scoped_text(
            raw_params.get("remove_axes", ""),
            normalizer=_normalize_axis_token,
            allowed_values=_VALID_AXIS_VALUES,
        ),
        "keep_axes": _parse_optional_scoped_text(
            raw_params.get("keep_axes", ""),
            normalizer=_normalize_axis_token,
            allowed_values=_VALID_AXIS_VALUES,
        ),
        "remove_landmark_types": _parse_optional_scoped_text(
            raw_params.get("remove_landmark_types", ""),
            normalizer=_normalize_landmark_type_token,
            allowed_values=_VALID_LANDMARK_TYPE_VALUES,
        ),
        "keep_landmark_types": _parse_optional_scoped_text(
            raw_params.get("keep_landmark_types", ""),
            normalizer=_normalize_landmark_type_token,
            allowed_values=_VALID_LANDMARK_TYPE_VALUES,
        ),
        "remove_keypoints": _parse_optional_model_mapping(raw_params.get("remove_keypoints", "")),
        "keep_keypoints": _parse_optional_model_mapping(raw_params.get("keep_keypoints", "")),
        "remove_areas": _parse_optional_model_mapping(raw_params.get("remove_areas", "")),
        "keep_areas": _parse_optional_model_mapping(raw_params.get("keep_areas", "")),
        "n_jobs": int(raw_params.get("n_jobs", 1)),
        "csv__read_chunk_rows": int(raw_params.get("csv__read_chunk_rows", 10000)),
    }


def filtrar_landmarks_desde_ui(
    *,
    auto_use_defaults: bool = False,
    offer_defaults_bypass: bool = True,
    return_dataframe: bool = True,
) -> Optional[pd.DataFrame]:
    selected_file, raw_params = DynamicUIInput.request_input(
        file_title="Seleccione el CSV de landmarks",
        filetypes=UI_FILE_TYPES,
        arguments=_build_ui_arguments(),
        multiple_files=False,
        auto_use_defaults=auto_use_defaults,
        offer_defaults_bypass=offer_defaults_bypass,
    )

    if not selected_file or raw_params is None:
        return None

    try:
        filter_kwargs = _build_filter_kwargs_from_ui(raw_params)
    except ValueError as exc:
        print(f"No se pudo interpretar la configuración indicada: {exc}")
        return None

    input_csv = str(selected_file)
    output_csv = _build_output_csv_path(input_csv, str(raw_params.get("output_suffix", DEFAULT_OUTPUT_SUFFIX)))
    filtered_df = filtrar_landmarks(
        input_data=input_csv,
        output_csv=output_csv,
        return_dataframe=return_dataframe,
        **filter_kwargs,
    )
    print(f"CSV filtrado guardado en: {output_csv}")
    return filtered_df


if __name__ == "__main__":
    
    import time
    start_time = time.time()
    
    filtrar_landmarks_desde_ui(return_dataframe=False)
    
    elapsed_time = time.time() - start_time
    print(f"\nTiempo total de ejecución: {elapsed_time:.2f} segundos ({elapsed_time/60:.2f} minutos)")