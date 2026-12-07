"""
===============================================================================
MANUAL DE USO DE LA BIBLIOTECA - LandmarkParsing v0.0.1
===============================================================================
Este módulo centraliza el parseo de nombres de columnas de landmarks en una
única clase. El objetivo es evitar múltiples funciones sueltas expuestas y 
estandarizar los resultados mediante objetos de datos estructurados.

Estructuras de Datos de Salida:
- ParsedLandmarkColumn: Objeto inmutable (dataclass) devuelto al parsear una columna.
    Atributos:
    * raw_text (str): El nombre original de la columna.
    * tokens (Tuple[str, ...]): Fragmentos del nombre separados por guiones o espacios.
    * axis (Optional[str]): El eje detectado (ej. 'x', 'y', 'z').
    * base (Optional[str]): Nombre base canonico sin el eje y estable frente al orden de tokens.
    * frame_idx (Optional[int]): El índice numérico del fotograma, si existe.
    * model (str): El modelo anatómico inferido (ej. 'pose', 'left_hand', 'face').
    * normalized_kp (str): Nombre del keypoint normalizado, sin referencias al frame ni al eje.
    * flexible (Optional[FlexibleLandmark]): Metadatos extendidos si la columna es temporal.

- FlexibleLandmark: Objeto inmutable anidado dentro de `ParsedLandmarkColumn.flexible`.
    Atributos:
    * frame (int): Índice numérico del fotograma.
    * kp (Optional[int]): Índice numérico del keypoint, si existe en el nombre.
    * axis (str): Eje de coordenadas detectado.
    * component (str): Componente semántico inferido (ej. 'left', 'hand', 'pose').

Métodos principales y sus retornos:
- LandmarkParsing.parse_column_metadata(text, model_name=None, strict=False)
    Retorna: ParsedLandmarkColumn

- LandmarkParsing.parse_columns_metadata(columns, model_name=None, strict=False)
    Retorna: List[ParsedLandmarkColumn]

- LandmarkParsing.infer_axis_groups_with_metadata(all_columns, axes=None, group_size=None, model_name=None, strict=False)
    Retorna: List[dict]
    Detalle: Genera agrupaciones entre ejes soportados ('x', 'y', 'z').
    Si `group_size=None`, agrupa juntos todos los ejes disponibles para una base.
    Si `group_size=2`, genera pares. Si `group_size=3`, genera tripletas.
    El usuario puede restringir ejes con `axes`, por ejemplo ('x', 'z').

- LandmarkParsing.build_frame_to_columns(columns, model_name=None, strict=False)
    Retorna: Dict[int, List[object]]
    Detalle: Mapeo donde la clave es el índice del fotograma y el valor la lista de columnas.

- LandmarkParsing.extract_frame_indices(columns, axis_filter=None, component_filter=None, model_name=None, strict=False)
    Retorna: List[int]
    Detalle: Lista ordenada de índices numéricos de fotogramas detectados.

- LandmarkParsing.canonicalize_temporal_column_name(column_name)
    Retorna: str
    Detalle: Reemplaza el número del fotograma por el literal '{frame}'.

- LandmarkParsing.rename_temporal_column_to_target_index(column_name, new_frame_index)
    Retorna: str
    Detalle: Reemplaza el número del fotograma actual por el nuevo índice proporcionado.

- LandmarkParsing.clear_cache()
    Retorna: None (Limpia la memoria caché interna lru_cache).

Diseño:
- API centrada en objetos estructurados para permitir acceso directo por punto (ej. `parsed.model`).
- Tipado estricto sin dependencias de diccionarios estándar para el parseo unitario.
- Excepciones centralizadas a través de `LandmarkParsingError`.

Formatos soportados:
- Separadores: `_`, `-`, `.`, espacios.
- Eje (`x`, `y`, `z`) al inicio, en medio o al final del nombre.
- Frame en formatos `frame_12`, `frame12`, `f_12`, `f12`, en cualquier posición.
- Keypoint en formatos `kp_0`, `kp0`, `k_0`, `lm0`, `landmark_0`, en cualquier posición.
- Orden flexible de tokens. Ejemplos válidos:
    `pose_x_frame_12`
    `x_pose_frame_12`
    `frame_12_pose_x`
    `pose_kp_0_z_frame_12`
    `left-hand-landmark3-y-f12`

Validación:
- El uso del argumento `strict=True` obliga a que las columnas procesadas cumplan
  estrictamente el formato de un landmark temporal válido con frame y eje.
  El índice de keypoint es opcional. De lo contrario, se lanza
  un `LandmarkParsingError`.

Ejemplo de uso:
    parsed = LandmarkParsing.parse_column_metadata("pose_x_frame_12")
    print(parsed.model)              # Salida: 'pose'
    print(parsed.frame_idx)          # Salida: 12
    print(parsed.flexible.axis)      # Salida: 'x'

    parsed_kp = LandmarkParsing.parse_column_metadata("pose_kp_0_x_frame_12")
    print(parsed_kp.flexible.kp)     # Salida: 0

    grupos = LandmarkParsing.infer_axis_groups_with_metadata(df.columns)
    pares_xz = LandmarkParsing.infer_axis_groups_with_metadata(df.columns, axes=("x", "z"), group_size=2)
    tripletas_xyz = LandmarkParsing.infer_axis_groups_with_metadata(df.columns, axes=("x", "y", "z"), group_size=3)

===============================================================================
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
import re
from typing import Dict, List, Optional, Sequence, Tuple

__all__ = [
    "LandmarkParsing",
    "ParsedLandmarkColumn",
    "FlexibleLandmark",
    "LandmarkParsingError",
]

_FRAME_TOKEN_PATTERN = re.compile(r"(?i)(^|[_\-\.\s])(frame|f)([_\-\.\s]?)(\d+)(?=$|[_\-\.\s])")
_TOKEN_SPLIT_PATTERN = re.compile(r"[_\-\.\s]+")
_NON_ALNUM_PATTERN = re.compile(r"[^a-z0-9]+")
_FRAME_SINGLE_TOKEN_PATTERN = re.compile(r"^(?:f|frame)(\d+)$")
_KP_SINGLE_TOKEN_PATTERN = re.compile(r"^(?:kp|k|lm|landmark)(\d+)$")
_LANDMARK_TYPE_TOKEN_PATTERN = re.compile(r"^l(?:w|n|world|normalized)$")
_LANDMARK_TYPE_MAP = {
    "w": "world",
    "n": "normalized",
    "world": "world",
    "normalized": "normalized",
}
_CANONICAL_AXIS_ORDER = ("x", "y", "z")
_AXIS_TOKENS = frozenset({"x", "y", "z"})
_FRAME_MARKER_TOKENS = frozenset({"f", "frame"})
_KEYPOINT_MARKER_TOKENS = frozenset({"kp", "k", "lm", "landmark"})
_LANDMARK_HINT_TOKENS = frozenset({"pose", "face", "hand", "hands", "mano", "facemesh"})
_MODEL_CLEANUP_PATTERNS = {
    "left_hand": re.compile(r"left[_\-\.\s]?hand|hand[_\-\.\s]?left|lefthand|mano[_\-\.\s]?izq"),
    "right_hand": re.compile(r"right[_\-\.\s]?hand|hand[_\-\.\s]?right|righthand|mano[_\-\.\s]?der"),
    "hands": re.compile(r"hands?|mano"),
    "pose": re.compile(r"pose|body|cuerpo"),
    "face": re.compile(r"face|facemesh|meshface|facial"),
}


@dataclass(frozen=True, slots=True)
class FlexibleLandmark:
    frame: int
    kp: Optional[int]
    axis: str
    component: str


@dataclass(frozen=True, slots=True)
class ParsedLandmarkColumn:
    raw_text: str
    tokens: Tuple[str, ...]
    axis: Optional[str]
    base: Optional[str]
    frame_idx: Optional[int]
    model: str
    normalized_kp: str
    landmark_type: Optional[str]
    flexible: Optional[FlexibleLandmark]


class LandmarkParsingError(ValueError):
    """Error de validación de parseo en columnas de landmarks."""


def _normalize_model_override(model_name: Optional[str]) -> Optional[str]:
    if model_name is None:
        return None

    normalized_name = str(model_name).strip().lower()
    return normalized_name or None


def _normalize_axis_value(axis: object) -> str:
    axis_value = str(axis).strip().lower()
    if axis_value not in _AXIS_TOKENS:
        raise LandmarkParsingError(
            f"Eje no soportado: '{axis}'. Se esperaban ejes dentro de {_CANONICAL_AXIS_ORDER}."
        )
    return axis_value


def _normalize_axis_sequence(axes: Optional[Sequence[str]]) -> Tuple[str, ...]:
    if axes is None:
        return _CANONICAL_AXIS_ORDER

    normalized_axes: List[str] = []
    seen_axes = set()
    for axis in axes:
        axis_value = _normalize_axis_value(axis)
        if axis_value not in seen_axes:
            normalized_axes.append(axis_value)
            seen_axes.add(axis_value)

    if len(normalized_axes) < 2:
        raise LandmarkParsingError("Se requieren al menos dos ejes distintos para inferir agrupaciones.")

    return tuple(normalized_axes)


def _normalize_group_size(group_size: Optional[int], axis_count: int) -> Optional[int]:
    if group_size is None:
        return None

    group_size_value = int(group_size)
    if group_size_value < 2:
        raise LandmarkParsingError("El tamano de grupo debe ser al menos 2.")
    if group_size_value > axis_count:
        raise LandmarkParsingError(
            f"El tamano de grupo {group_size_value} excede la cantidad de ejes solicitados ({axis_count})."
        )

    return group_size_value


def _matches_component_filter(component_value: str, component_name: str, model_name: str) -> bool:
    candidate_values = {component_name, model_name}
    candidate_values.update(token for token in component_name.split("_") if token)
    candidate_values.update(token for token in model_name.split("_") if token)
    return component_value in candidate_values


def _extract_landmark_type(tokens: Sequence[str]) -> Optional[str]:
    for token in tokens:
        normalized_token = token.strip().lower()
        if _LANDMARK_TYPE_TOKEN_PATTERN.match(normalized_token):
            return _LANDMARK_TYPE_MAP.get(normalized_token[1:], None)
    return None


def _extract_temporal_token_parts(
    tokens: Sequence[str],
) -> Tuple[Optional[str], Optional[int], Optional[int], Tuple[str, ...]]:
    axis_positions = [idx for idx, token in enumerate(tokens) if token in _AXIS_TOKENS]
    frame_idx: Optional[int] = None
    kp_idx: Optional[int] = None
    axis: Optional[str] = None
    consumed_positions: set[int] = set()

    for idx, token in enumerate(tokens):
        if _LANDMARK_TYPE_TOKEN_PATTERN.match(token.lower()):
            consumed_positions.add(idx)
            continue

        if len(axis_positions) == 1 and axis is None and token in _AXIS_TOKENS:
            axis = token
            consumed_positions.add(idx)
            continue

        match_frame = _FRAME_SINGLE_TOKEN_PATTERN.match(token)
        if match_frame:
            if frame_idx is None:
                frame_idx = int(match_frame.group(1))
            consumed_positions.add(idx)
            continue

        if token in _FRAME_MARKER_TOKENS and idx + 1 < len(tokens) and tokens[idx + 1].isdigit():
            if frame_idx is None:
                frame_idx = int(tokens[idx + 1])
            consumed_positions.update({idx, idx + 1})
            continue

        match_kp = _KP_SINGLE_TOKEN_PATTERN.match(token)
        if kp_idx is None and match_kp:
            kp_idx = int(match_kp.group(1))
            consumed_positions.add(idx)
            continue

        if token in _KEYPOINT_MARKER_TOKENS and idx + 1 < len(tokens) and tokens[idx + 1].isdigit():
            if kp_idx is None:
                kp_idx = int(tokens[idx + 1])
            consumed_positions.update({idx, idx + 1})
            continue

    semantic_tokens = tuple(token for idx, token in enumerate(tokens) if idx not in consumed_positions)
    return axis, frame_idx, kp_idx, semantic_tokens


def _detect_model_from_token_set(token_set: set[str], joined: str) -> str:
    left_tokens = {"left", "izq"}
    right_tokens = {"right", "der"}

    if ((token_set & left_tokens) and ({"hand", "mano"} & token_set)) or "lefthand" in joined or "hand_left" in joined:
        return "left_hand"
    if ((token_set & right_tokens) and ({"hand", "mano"} & token_set)) or "righthand" in joined or "hand_right" in joined:
        return "right_hand"
    if {"hand", "hands", "mano"} & token_set:
        return "hands"
    if {"pose", "body", "cuerpo"} & token_set:
        return "pose"
    if "face" in token_set or "facemesh" in token_set or "meshface" in joined or "facial" in token_set:
        return "face"
    return "other"


def _infer_component_from_semantic_tokens(semantic_tokens: List[str]) -> str:
    normalized_tokens = [t for t in semantic_tokens if not _LANDMARK_TYPE_TOKEN_PATTERN.match(t.lower())]
    token_set = set(normalized_tokens)
    has_hand = bool({"hand", "mano", "wrist", "finger", "palm"} & token_set)
    has_left = bool({"left", "izq", "l"} & token_set)
    has_right = bool({"right", "der", "r"} & token_set)

    if {"face", "facial", "facemesh"} & token_set:
        return "face"
    if {"pose", "body", "cuerpo"} & token_set:
        return "pose"
    if has_hand and has_left:
        return "left"
    if has_hand and has_right:
        return "right"
    if has_hand:
        return "hand"
    if has_left:
        return "left"
    if has_right:
        return "right"
    return "_".join(semantic_tokens) if semantic_tokens else "unknown"


def _extract_axis_and_base_from_original(tokens: Sequence[str]) -> Tuple[Optional[str], Optional[str]]:
    axis, frame_idx, kp_idx, semantic_tokens = _extract_temporal_token_parts(tokens)
    if axis is None:
        return None, None

    base_tokens = list(semantic_tokens)
    if kp_idx is not None:
        base_tokens.extend(["kp", str(kp_idx)])
    if frame_idx is not None:
        base_tokens.extend(["frame", str(frame_idx)])

    base_value = "_".join(base_tokens).strip("_")
    return axis, base_value or None


def _normalize_keypoint_name(tokens: Sequence[str], model_value: str) -> str:
    filtered_tokens: List[str] = []
    skip_next = False

    for idx, token in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue

        if token in _AXIS_TOKENS:
            continue

        if _LANDMARK_TYPE_TOKEN_PATTERN.match(token.lower()):
            continue

        if _FRAME_SINGLE_TOKEN_PATTERN.match(token):
            continue

        if token in _FRAME_MARKER_TOKENS and idx + 1 < len(tokens) and tokens[idx + 1].isdigit():
            skip_next = True
            continue

        filtered_tokens.append(token)

    key = "_".join(filtered_tokens)

    model_cleanup_pattern = _MODEL_CLEANUP_PATTERNS.get(model_value)
    if model_cleanup_pattern is not None:
        key = model_cleanup_pattern.sub("_", key)

    key = _NON_ALNUM_PATTERN.sub("_", key).strip("_")
    return key or "kp"


def _parse_flexible_tokens(tokens: Sequence[str], default_frame_idx: Optional[int]) -> Optional[FlexibleLandmark]:
    flex_axis, parsed_frame_idx, flex_kp_index, semantic_tokens = _extract_temporal_token_parts(tokens)
    flex_frame = parsed_frame_idx if parsed_frame_idx is not None else default_frame_idx

    if flex_frame is None or flex_axis is None:
        return None

    component_name = _infer_component_from_semantic_tokens(list(semantic_tokens))
    return FlexibleLandmark(
        frame=int(flex_frame),
        kp=None if flex_kp_index is None else int(flex_kp_index),
        axis=str(flex_axis),
        component=str(component_name),
    )


@lru_cache(maxsize=262144)
def _parse_column_metadata_cached(text: str, model_override: Optional[str] = None) -> ParsedLandmarkColumn:
    normalized_value = text.strip().lower()
    tokens = tuple(token for token in _TOKEN_SPLIT_PATTERN.split(normalized_value) if token)
    token_set = set(tokens)
    joined_tokens = "_".join(tokens)
    axis, base = _extract_axis_and_base_from_original(tokens)

    match_frame = _FRAME_TOKEN_PATTERN.search(normalized_value)
    frame_idx = int(match_frame.group(4)) if match_frame else None
    inferred_model = _detect_model_from_token_set(token_set, joined_tokens)

    model = _normalize_model_override(model_override) or inferred_model
    normalized_kp = _normalize_keypoint_name(tokens, model)
    landmark_type = _extract_landmark_type(tokens)

    return ParsedLandmarkColumn(
        raw_text=text,
        tokens=tokens,
        axis=axis,
        base=base,
        frame_idx=frame_idx,
        model=model,
        normalized_kp=normalized_kp,
        landmark_type=landmark_type,
        flexible=_parse_flexible_tokens(tokens, frame_idx),
    )


class LandmarkParsing:
    """
    Clase central para parsear y transformar nombres de columnas de landmarks.
    """

    @classmethod
    def clear_cache(cls) -> None:
        _parse_column_metadata_cached.cache_clear()

    @classmethod
    def _looks_like_temporal_landmark(cls, parsed: ParsedLandmarkColumn) -> bool:
        token_set = set(parsed.tokens)

        has_frame_marker = parsed.frame_idx is not None or bool(token_set & _FRAME_MARKER_TOKENS)
        if has_frame_marker:
            return True

        has_axis_marker = parsed.axis is not None or bool(token_set & _AXIS_TOKENS)
        has_landmark_hint = bool(token_set & (_KEYPOINT_MARKER_TOKENS | _LANDMARK_HINT_TOKENS))
        if has_axis_marker and has_landmark_hint:
            return True

        return False

    @classmethod
    def _validate_parsed_column(cls, parsed: ParsedLandmarkColumn) -> None:
        if not cls._looks_like_temporal_landmark(parsed):
            return

        if parsed.flexible is None:
            raise LandmarkParsingError(
                "Columna con patrón parcial de landmark no parseable en modo estricto: "
                f"'{parsed.raw_text}'. Se esperaba formato temporal con frame y eje, con kp opcional."
            )

    @classmethod
    def parse_columns_metadata(
        cls,
        columns: Sequence[object],
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> List[ParsedLandmarkColumn]:
        normalized_model_name = _normalize_model_override(model_name)
        parsed_columns = [_parse_column_metadata_cached(str(column), normalized_model_name) for column in columns]
        if strict:
            for parsed in parsed_columns:
                cls._validate_parsed_column(parsed)
        return parsed_columns

    @classmethod
    def _collect_axis_columns(
        cls,
        all_columns: Sequence[object],
        requested_axes: Sequence[str],
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> Tuple[Dict[str, Dict[str, object]], Dict[str, ParsedLandmarkColumn]]:
        grouped: Dict[str, Dict[str, object]] = {}
        base_metadata: Dict[str, ParsedLandmarkColumn] = {}
        requested_axis_set = set(requested_axes)

        parsed_columns = cls.parse_columns_metadata(all_columns, model_name=model_name, strict=strict)
        for column, parsed in zip(all_columns, parsed_columns):
            axis = parsed.axis
            base = parsed.base
            if axis not in requested_axis_set or not base:
                continue

            axis_columns = grouped.setdefault(base, {})
            if strict and axis in axis_columns:
                raise LandmarkParsingError(
                    "Se detectaron columnas duplicadas para el eje "
                    f"'{axis}' en la base '{base}': '{axis_columns[axis]}' y '{column}'."
                )

            axis_columns[axis] = column
            base_metadata.setdefault(base, parsed)

        return grouped, base_metadata

    @classmethod
    def infer_axis_groups_with_metadata(
        cls,
        all_columns: Sequence[object],
        axes: Optional[Sequence[str]] = None,
        group_size: Optional[int] = None,
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> List[dict]:
        requested_axes = _normalize_axis_sequence(axes)
        normalized_group_size = _normalize_group_size(group_size, len(requested_axes))
        grouped, base_metadata = cls._collect_axis_columns(
            all_columns,
            requested_axes,
            model_name=model_name,
            strict=strict,
        )

        group_records: List[dict] = []
        for base, axis_columns in grouped.items():
            available_axes = tuple(axis for axis in requested_axes if axis in axis_columns)
            if len(available_axes) < 2:
                continue

            base_parsed = base_metadata[base]
            frame_idx = base_parsed.frame_idx

            axis_groups = (available_axes,)
            if normalized_group_size is not None:
                if len(available_axes) < normalized_group_size:
                    continue
                axis_groups = combinations(available_axes, normalized_group_size)

            for axis_group in axis_groups:
                group_records.append(
                    {
                        "base": base,
                        "axes": tuple(axis_group),
                        "columns": {axis: axis_columns[axis] for axis in axis_group},
                        "frame_idx": frame_idx,
                        "frame": f"frame_{frame_idx}" if frame_idx is not None else "__all_frames__",
                        "model": base_parsed.model,
                        "keypoint": base_parsed.normalized_kp,
                        "landmark_type": base_parsed.landmark_type,
                    }
                )

        if strict and not group_records:
            raise LandmarkParsingError(
                "No se detectaron agrupaciones de ejes válidas en modo estricto para las columnas proporcionadas."
            )

        return group_records
    @classmethod
    def build_frame_to_columns(
        cls,
        columns: Sequence[object],
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> Dict[int, List[object]]:
        frame_to_columns: Dict[int, List[object]] = {}
        parsed_columns = cls.parse_columns_metadata(columns, model_name=model_name, strict=strict)
        for column, parsed in zip(columns, parsed_columns):
            frame_idx = parsed.frame_idx
            if frame_idx is not None:
                frame_to_columns.setdefault(frame_idx, []).append(column)

        if strict and not frame_to_columns:
            raise LandmarkParsingError(
                "No se detectaron índices de frame válidos en modo estricto para las columnas proporcionadas."
            )
        return frame_to_columns

    @classmethod
    def _replace_temporal_suffix(cls, column_name: object, replacement: str) -> Tuple[str, bool]:
        text = str(column_name)
        new_text, count = _FRAME_TOKEN_PATTERN.subn(
            lambda match: f"{match.group(1)}{match.group(2)}{match.group(3)}{replacement}",
            text,
            count=1,
        )
        return new_text, bool(count)

    @classmethod
    def canonicalize_temporal_column_name(cls, column_name: object) -> str:
        new_text, replaced = cls._replace_temporal_suffix(column_name, "{frame}")
        return new_text if replaced else str(column_name)

    @classmethod
    def rename_temporal_column_to_target_index(cls, column_name: object, new_frame_index: int) -> str:
        target = str(int(new_frame_index))
        new_text, replaced = cls._replace_temporal_suffix(column_name, target)
        return new_text if replaced else f"{column_name}_frame{target}"

    @classmethod
    def extract_frame_indices(
        cls,
        columns: Sequence[object],
        axis_filter: Optional[str] = None,
        component_filter: Optional[str] = None,
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> List[int]:
        axis_value = _normalize_axis_value(axis_filter) if axis_filter is not None else None
        component_value = str(component_filter).strip().lower() if component_filter is not None else None
        if component_value == "":
            component_value = None

        frame_set = set()
        parsed_columns = cls.parse_columns_metadata(columns, model_name=model_name, strict=strict)
        for parsed_column in parsed_columns:
            flexible = parsed_column.flexible
            if flexible is None:
                continue

            if axis_value is not None and flexible.axis.lower() != axis_value:
                continue

            if component_value is not None:
                component_name = flexible.component.lower()
                parsed_model_name = parsed_column.model.lower()
                if not _matches_component_filter(component_value, component_name, parsed_model_name):
                    continue

            frame_set.add(int(flexible.frame))

        if strict and not frame_set:
            raise LandmarkParsingError(
                "No se extrajeron frames válidos en modo estricto con los filtros indicados."
            )

        return sorted(frame_set)

    @classmethod
    def parse_column_metadata(
        cls,
        text: object,
        model_name: Optional[str] = None,
        strict: bool = False,
    ) -> ParsedLandmarkColumn:
        parsed = _parse_column_metadata_cached(str(text), _normalize_model_override(model_name))
        if strict:
            cls._validate_parsed_column(parsed)
        return parsed