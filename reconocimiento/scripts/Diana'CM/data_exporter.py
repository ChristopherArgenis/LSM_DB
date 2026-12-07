
"""
Exportador de Datos.

Contiene funciones para extraer datos de landmarks y guardarlos en CSV.
"""

import os

import pandas as pd
import numpy as np
from typing import Any, Dict, Iterable, List, Optional, Union


ResultItem = Dict[str, Any]
ResultAttrMap = Dict[str, Union[str, List[str]]]
COORD_FIELD_MAP = {'X': 'x', 'Y': 'y', 'Z': 'z'}
ID_COLUMNS = ['model', 'instance_id', 'landmark_type', 'landmark_space']
ORDEN_EXPORT_DEFAULT = ['frame', 'landmark_source', 'keypoint_id', 'coord']


def _coord_columns(coordenadas_extraer: List[str]) -> List[str]:
    return [COORD_FIELD_MAP[c] for c in coordenadas_extraer if c in COORD_FIELD_MAP]


def _modelo_base(modelo: str) -> str:
    if modelo.endswith('_task'):
        return modelo[:-5]
    if modelo.endswith('_solutions'):
        return modelo[:-10]
    return modelo


def _normalizar_result_attrs(result_attrs: Union[str, List[str], None]) -> List[str]:
    """Normaliza un atributo o lista de atributos a lista."""
    if result_attrs is None:
        return []
    return [result_attrs] if isinstance(result_attrs, str) else result_attrs


def _obtener_area(attr_name: str) -> str:
    """Mapea un atributo a un área genérica."""
    if 'face' in attr_name:
        return 'face'
    if 'pose' in attr_name:
        return 'pose'
    if 'hand' in attr_name:
        return 'hands'
    return 'unknown'


def _resolver_config_area(config: Any, area: str, default_if_none: Any = None) -> Any:
    if config is None:
        return default_if_none
    if isinstance(config, dict):
        return config.get(area, default_if_none)
    return config


def _debe_procesar_area(area: str, keep_models: Optional[List[str]], *configs: Any) -> bool:
    if keep_models is not None and area not in keep_models:
        return False
    for cfg in configs:
        if isinstance(cfg, dict) and area not in cfg:
            return False
    return True


def _handedness_label_task(result: Any, instance_idx: int) -> Optional[str]:
    handedness_list = getattr(result, 'handedness', None)
    if not handedness_list or instance_idx >= len(handedness_list):
        return None

    category_group = handedness_list[instance_idx]
    if not category_group:
        return None

    category = category_group[0]
    label = getattr(category, 'category_name', None)
    return label.lower() if isinstance(label, str) else None


def _handedness_label_solutions(result: Any, instance_idx: int) -> Optional[str]:
    multi_handedness = getattr(result, 'multi_handedness', None)
    if not multi_handedness or instance_idx >= len(multi_handedness):
        return None

    handedness = multi_handedness[instance_idx]
    classifications = getattr(handedness, 'classification', None)
    if not classifications:
        return None

    label = getattr(classifications[0], 'label', None)
    return label.lower() if isinstance(label, str) else None


def _handedness_normalizada(modelo: str, result: Any, instance_idx: int) -> Optional[str]:
    """Devuelve handedness normalizado al espejo visual del frame."""
    if _modelo_base(modelo) != 'hand':
        return None

    label = None
    if modelo.endswith('_task'):
        label = _handedness_label_task(result, instance_idx)
    elif modelo.endswith('_solutions'):
        label = _handedness_label_solutions(result, instance_idx)

    if label == 'left':
        return 'right'
    if label == 'right':
        return 'left'

    return None


def _resolver_landmark_source(modelo: str, result: Any, attr_name: str, instance_idx: int, unir_manos: Optional[str] = None) -> str:
    """Devuelve el nombre de origen que viajará al CSV y al nombre de columna."""
    if _modelo_base(modelo) != 'hand' or 'hand' not in attr_name:
        return attr_name

    if unir_manos is not None:
        return f'{unir_manos}_hand_landmarks'

    handedness = _handedness_normalizada(modelo, result, instance_idx)
    if handedness in {'left', 'right'}:
        return f'{handedness}_hand_landmarks'

    return attr_name


def _instance_id_estable(modelo: str, result: Any, attr_name: str, instance_idx: int) -> int:
    """Devuelve un `instance_id` numérico secuencial por detección."""
    return instance_idx


def _iterar_landmark_lists(modelo: str, landmark_lists: Any) -> Iterable[Any]:
    """Unifica estructura para iterar landmarks entre modelos tasks/solutions."""
    if not landmark_lists:
        return []

    if _modelo_base(modelo) == 'holistic':
        return [landmark_lists] if landmark_lists else []

    if isinstance(landmark_lists, list):
        return landmark_lists

    return [landmark_lists]


def _landmarks_to_process(landmark_list: Any) -> Any:
    """Devuelve iterable de landmarks (usa `.landmark` cuando aplica)."""
    return landmark_list.landmark if hasattr(landmark_list, 'landmark') else landmark_list


def _incluir_keypoint(kp_idx: int, keypoints_extraer: Optional[Union[List[int], List[str]]]) -> bool:
    """Determina si un índice de keypoint debe incluirse en la exportación."""
    if not keypoints_extraer:
        return True
    return kp_idx in keypoints_extraer


def _map_to_world_attr(attr_name: str) -> Optional[str]:
    if attr_name.endswith('_landmarks'):
        return attr_name.replace('_landmarks', '_world_landmarks')
    if attr_name.endswith('_landmark'):
        return attr_name.replace('_landmark', '_world_landmark')
    return None


def _crear_fila_base(
    modelo: str,
    attr_name: str,
    instance_idx: int,
    kp_idx: int,
    frame_idx: Optional[int],
    is_video: bool,
    landmark_space: str,
    landmark_source: Optional[str] = None,
) -> Dict[str, Any]:
    """Crea el diccionario base para una fila de salida."""
    landmark_type_value = 'holistic_landmarks' if _modelo_base(modelo) == 'holistic' else attr_name

    row = {
        'model': modelo,
        'instance_id': instance_idx,
        'landmark_type': landmark_type_value,
        'landmark_source': landmark_source or attr_name,
        'keypoint_id': kp_idx,
        'landmark_space': landmark_space,
    }
    if is_video and frame_idx is not None:
        row['frame'] = frame_idx
    return row


def _agregar_coordenadas(row: Dict[str, Any], landmark: Any, coordenadas_extraer: List[str]) -> None:
    """Agrega al `row` las coordenadas solicitadas usando un mapeo explícito."""
    for coord in coordenadas_extraer:
        field_name = COORD_FIELD_MAP.get(coord)
        if not field_name:
            continue
        row[field_name] = getattr(landmark, field_name, float('nan'))


def _default_keypoint_count(attr_name: str) -> int:
    if 'pose' in attr_name:
        return 33
    if 'hand' in attr_name:
        return 21
    if 'face' in attr_name:
        return 468
    return 0


def _instancias_esperadas(modelo: str, attr_name: str, observed_instance_ids: List[int]) -> List[int]:
    if observed_instance_ids:
        return observed_instance_ids

    if _modelo_base(modelo) == 'hand' and 'hand' in attr_name:
        return []

    return [0]


def _keypoints_objetivo(
    modelo: str,
    attr_name: str,
    instance_id: int,
    keypoints_extraer: Optional[Union[List[int], List[str]]],
    observed_max_map: Dict[tuple, int],
) -> List[int]:
    if keypoints_extraer:
        keypoints_enteros = [kp for kp in keypoints_extraer if isinstance(kp, int)]
        if keypoints_enteros:
            return sorted(set(keypoints_enteros))

    observed_max = observed_max_map.get((modelo, attr_name, instance_id))
    if observed_max is not None and observed_max >= 0:
        return list(range(observed_max + 1))

    default_count = _default_keypoint_count(attr_name)
    return list(range(default_count)) if default_count > 0 else []


def _completar_huecos_con_nan(
    data_rows: List[Dict[str, Any]],
    results_data: List[ResultItem],
    result_attr_map: ResultAttrMap,
    modo_procesamiento: str,
    keypoints_extraer: Optional[Union[List[int], List[str], Dict[str, List[int]]]],
    coordenadas_extraer: Union[List[str], Dict[str, List[str]]],
    landmark_space: Union[str, List[str], Dict[str, Union[str, List[str]]]] = 'normalized',
    keep_models: Optional[List[str]] = None,
    unir_manos: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if not results_data:
        return data_rows

    base_df = pd.DataFrame(data_rows)

    observed_max_map: Dict[tuple, int] = {}
    if not base_df.empty and 'keypoint_id' in base_df.columns and 'landmark_source' in base_df.columns:
        grouped = (
            base_df.groupby(['model', 'landmark_source', 'instance_id'])['keypoint_id']
            .max()
            .dropna()
            .astype(int)
        )
        observed_max_map = grouped.to_dict()

    expected_rows: List[Dict[str, Any]] = []
    is_video = (modo_procesamiento == 'video')

    for data_item in results_data:
        modelo = data_item['modelo']
        frame_idx = data_item.get('frame_idx')
        result_attrs = _normalizar_result_attrs(result_attr_map.get(modelo))
        if not result_attrs:
            continue

        for attr_name in result_attrs:
            area = _obtener_area(attr_name)
            if not _debe_procesar_area(area, keep_models, keypoints_extraer, coordenadas_extraer, landmark_space):
                continue
            
            kp_area = _resolver_config_area(keypoints_extraer, area)
            coords_area = _resolver_config_area(coordenadas_extraer, area, ['X', 'Y', 'Z'])
            space_area = _resolver_config_area(landmark_space, area, 'normalized')
            
            coord_cols = _coord_columns(coords_area)

            landmark_lists = getattr(data_item.get('resultado'), attr_name, None)
            if landmark_lists is None:
                continue

            landmark_type_value = 'holistic_landmarks' if _modelo_base(modelo) == 'holistic' else attr_name

            for instance_idx, landmark_list in enumerate(_iterar_landmark_lists(modelo, landmark_lists)):
                if not landmark_list:
                    continue

                instance_id = _instance_id_estable(modelo, data_item.get('resultado'), attr_name, instance_idx)
                landmark_source = _resolver_landmark_source(modelo, data_item.get('resultado'), attr_name, instance_idx, unir_manos)
                keypoints = _keypoints_objetivo(
                    modelo,
                    landmark_source,
                    instance_id,
                    kp_area,
                    observed_max_map,
                )
                if not keypoints:
                    continue

                for kp_idx in keypoints:
                    space_codes = []
                    if isinstance(space_area, list):
                        if 'normalized' in space_area or 'both' in space_area: space_codes.append('N')
                        if 'world' in space_area or 'both' in space_area: space_codes.append('W')
                    else:
                        if space_area in ('normalized', 'both'): space_codes.append('N')
                        if space_area in ('world', 'both'): space_codes.append('W')
                    
                    space_codes = list(dict.fromkeys(space_codes))

                    for space_code in space_codes:
                        row: Dict[str, Any] = {
                            'model': modelo,
                            'instance_id': instance_id,
                            'landmark_type': landmark_type_value,
                            'landmark_source': landmark_source,
                            'landmark_space': space_code,
                            'keypoint_id': kp_idx,
                        }
                        if is_video and frame_idx is not None:
                            row['frame'] = frame_idx
                        for coord in coord_cols:
                            row[coord] = float('nan')
                        expected_rows.append(row)

    if not expected_rows:
        return data_rows

    expected_df = pd.DataFrame(expected_rows)
    if base_df.empty:
        return expected_df.to_dict(orient='records')

    for col in expected_df.columns:
        if col not in base_df.columns:
            base_df[col] = float('nan')

    key_cols = ['model', 'instance_id', 'landmark_type', 'landmark_source', 'landmark_space', 'keypoint_id']
    if is_video:
        key_cols.append('frame')

    merged_df = pd.concat([base_df, expected_df], ignore_index=True)
    merged_df = merged_df.drop_duplicates(subset=key_cols, keep='first')

    sort_cols = [col for col in ['model', 'instance_id', 'landmark_source', 'keypoint_id', 'frame'] if col in merged_df.columns]
    if sort_cols:
        merged_df = merged_df.sort_values(sort_cols).reset_index(drop=True)

    return merged_df.to_dict(orient='records')


def _normalizar_orden_export(orden_columnas: Optional[List[str]]) -> List[str]:
    aliases = {
        'frame': 'frame',
        'f': 'frame',
        'landmark_source': 'landmark_source',
        'landmark': 'landmark_source',
        'source': 'landmark_source',
        'lankmark source': 'landmark_source',
        'landmark_space': 'landmark_space',
        'space': 'landmark_space',
        'kp': 'keypoint_id',
        'keypoint': 'keypoint_id',
        'keypoint_id': 'keypoint_id',
        'coord': 'coord',
        'coordenada': 'coord',
        'coordenadas': 'coord',
    }

    if not orden_columnas:
        return ORDEN_EXPORT_DEFAULT.copy()

    orden_normalizado: List[str] = []
    for campo in orden_columnas:
        if not isinstance(campo, str):
            continue
        canonical = aliases.get(campo.strip().lower())
        if canonical and canonical not in orden_normalizado:
            orden_normalizado.append(canonical)

    for campo_default in ORDEN_EXPORT_DEFAULT:
        if campo_default not in orden_normalizado:
            orden_normalizado.append(campo_default)

    return orden_normalizado


def _parsear_columna_horizontal(col: str) -> Optional[Dict[str, Any]]:
    if not col.startswith('F'):
        return None

    parts = col.split('_')
    if len(parts) < 5:
        return None

    try:
        frame_num = int(parts[0][1:])

        kp_token_idx = next(i for i, token in enumerate(parts) if token.startswith('KP'))
        coord = parts[-1]

        # Determine presence of _L<space> token
        landmark_space = 'N'
        if kp_token_idx >= 2 and parts[kp_token_idx - 1].startswith('L'):
            landmark_space = parts[kp_token_idx - 1][1:].upper()
            landmark_source = '_'.join(parts[1:kp_token_idx - 1])
        else:
            landmark_source = '_'.join(parts[1:kp_token_idx])

        keypoint_id = int(parts[kp_token_idx][2:])
    except (ValueError, IndexError, StopIteration):
        return None

    return {
        'frame': frame_num,
        'landmark_source': landmark_source,
        'landmark_space': landmark_space,
        'keypoint_id': keypoint_id,
        'coord': coord,
    }


def _ordenar_columnas_horizontales(
    columnas: List[str],
    orden_columnas_horizontal: Optional[List[str]] = None,
) -> List[str]:
    """Ordena columnas tipo F<n>_<landmark_source>_KP<id>_<coord> usando orden configurable."""
    orden_campos = _normalizar_orden_export(orden_columnas_horizontal)
    coord_order = {'x': 0, 'y': 1, 'z': 2}

    def sort_key(col: str):
        parsed = _parsear_columna_horizontal(col)
        if parsed is None:
            return (10**9, 'zzz', 'Z', 10**9, 10**9, col)

        ordered_values = []
        for campo in orden_campos:
            if campo == 'coord':
                ordered_values.append(coord_order.get(parsed['coord'], 99))
            elif campo == 'landmark_space':
                ordered_values.append(parsed.get('landmark_space', 'N'))
            else:
                ordered_values.append(parsed.get(campo))

        # Keep deterministic between same parsed values
        return tuple(ordered_values + [col])

    return sorted(columnas, key=sort_key)


def _to_vertical_dataframe(
    data_rows: List[Dict[str, Any]],
    orden_columnas: Optional[List[str]] = None,
) -> pd.DataFrame:
    df = pd.DataFrame(data_rows)
    if df.empty:
        return df

    if 'landmark_source' not in df.columns:
        df['landmark_source'] = df['landmark_type']

    orden_campos = _normalizar_orden_export(orden_columnas)
    coord_cols = [c for c in ['x', 'y', 'z'] if c in df.columns]

    sort_map = {
        'frame': 'frame',
        'landmark_source': 'landmark_source',
        'keypoint_id': 'keypoint_id',
        'landmark_space': 'landmark_space',
    }

    sort_cols = [sort_map[campo] for campo in orden_campos if campo in sort_map and sort_map[campo] in df.columns]
    sort_cols = [col for col in ['model', 'instance_id', 'landmark_type', 'landmark_space'] + sort_cols if col in df.columns]

    if sort_cols:
        df = df.sort_values(sort_cols).reset_index(drop=True)

    ordered_cols: List[str] = [col for col in ['model', 'instance_id', 'landmark_type', 'landmark_space'] if col in df.columns]
    field_to_col = {
        'frame': 'frame',
        'landmark_source': 'landmark_source',
        'keypoint_id': 'keypoint_id',
        'landmark_space': 'landmark_space',
    }

    for campo in orden_campos:
        if campo == 'coord':
            for col in coord_cols:
                if col not in ordered_cols:
                    ordered_cols.append(col)
            continue

        mapped_col = field_to_col.get(campo)
        if mapped_col and mapped_col in df.columns and mapped_col not in ordered_cols:
            ordered_cols.append(mapped_col)

    for col in df.columns:
        if col not in ordered_cols:
            ordered_cols.append(col)

    return df[ordered_cols]


def _to_horizontal_dataframe(
    data_rows: List[Dict[str, Any]],
    orden_columnas_horizontal: Optional[List[str]] = None,
    columnas_fijas: bool = False,
    total_frames: Optional[int] = None,
    keep_models: Optional[List[str]] = None,
    keypoints_extraer: Optional[Union[List[int], List[str], Dict[str, List[int]]]] = None,
    coordenadas_extraer: Optional[Union[List[str], Dict[str, List[str]]]] = None,
    landmark_space_config: Union[str, List[str], Dict[str, Union[str, List[str]]]] = 'normalized',
) -> pd.DataFrame:
    """
    Convierte filas verticales a formato horizontal.

    Columnas resultantes (ejemplo):
    - model, instance_id, landmark_type,
        - frame_0_pose_landmarks_keypoint_0_x,
            frame_0_face_landmarks_keypoint_0_y, ...
    """
    df = pd.DataFrame(data_rows)

    if df.empty:
        return df

    coord_cols = [c for c in ['x', 'y', 'z'] if c in df.columns]
    if not coord_cols:
        return df[ID_COLUMNS].drop_duplicates().reset_index(drop=True)

    if 'frame' not in df.columns:
        df['frame'] = 0

    df = df.copy()
    df['frame'] = df['frame'].fillna(0).astype(int)
    df['keypoint_id'] = df['keypoint_id'].astype(int)

    if 'landmark_source' not in df.columns:
        df['landmark_source'] = df['landmark_type']

    combinaciones_df = df[['frame', 'landmark_source', 'landmark_space', 'keypoint_id']].drop_duplicates()

    if columnas_fijas:
        if keep_models is None:
            keep_models = []
            
        max_frame_observado = int(df['frame'].max()) if 'frame' in df.columns else 0
        total_f = total_frames if total_frames is not None else (max_frame_observado + 1)
        frames_pool = list(range(total_f))

        filas_artificiales = []
        mapeo_fuentes = {
            'hands': ['left_hand_landmarks', 'right_hand_landmarks'],
            'pose': ['pose_landmarks'],
            'face': ['face_landmarks']
        }

        for area in keep_models:
            if area not in mapeo_fuentes:
                continue

            fuentes = mapeo_fuentes[area]
            kp_area = _resolver_config_area(keypoints_extraer, area)

            if kp_area:
                keypoints = sorted(set([kp for kp in kp_area if isinstance(kp, int)]))
            else:
                default_count = _default_keypoint_count(fuentes[0])
                keypoints = list(range(default_count)) if default_count > 0 else []

            space_area = _resolver_config_area(landmark_space_config, area, 'normalized')
            space_codes_area = []
            if isinstance(space_area, list):
                if 'normalized' in space_area or 'both' in space_area: space_codes_area.append('N')
                if 'world' in space_area or 'both' in space_area: space_codes_area.append('W')
            else:
                if space_area in ('normalized', 'both'): space_codes_area.append('N')
                if space_area in ('world', 'both'): space_codes_area.append('W')
            space_codes_area = list(dict.fromkeys(space_codes_area))

            for frame in frames_pool:
                for fuente in fuentes:
                    for kp_id in keypoints:
                        for space_code in space_codes_area:
                            filas_artificiales.append({
                                'frame': frame,
                                'landmark_source': fuente,
                                'landmark_space': space_code,
                                'keypoint_id': kp_id
                            })
        if filas_artificiales:
            artificial_df = pd.DataFrame(filas_artificiales)
            combinaciones_df = pd.concat([combinaciones_df, artificial_df], ignore_index=True).drop_duplicates()

    combinaciones = (
        combinaciones_df
        .sort_values(['frame', 'landmark_source', 'landmark_space', 'keypoint_id'])
        .reset_index(drop=True)
    )
    def _short_landmark_source(source: Any) -> str:
        source_text = str(source)
        if source_text.endswith('_landmarks'):
            return source_text[:-10]
        if source_text.endswith('_landmark'):
            return source_text[:-9]
        return source_text

    def _get_valid_coords(source: str) -> List[str]:
        if not coordenadas_extraer:
            return coord_cols
        area = _obtener_area(source)
        coords_area = _resolver_config_area(coordenadas_extraer, area, ['X', 'Y', 'Z'])
        return [c for c in _coord_columns(coords_area) if c in coord_cols]

    expected_metric_cols = [
        f"F{int(row.frame)}_{_short_landmark_source(row.landmark_source)}_L{str(row.landmark_space).upper()}_KP{int(row.keypoint_id)}_{coord}"
        for row in combinaciones.itertuples(index=False)
        for coord in _get_valid_coords(row.landmark_source)
    ]

    melted = df.melt(
        id_vars=ID_COLUMNS + ['landmark_source', 'frame', 'keypoint_id'],
        value_vars=coord_cols,
        var_name='coord',
        value_name='value',
    )

    if coordenadas_extraer:
        unique_sources = melted['landmark_source'].unique()
        masks = []
        for source in unique_sources:
            valid_coords = _get_valid_coords(source)
            masks.append((melted['landmark_source'] == source) & melted['coord'].isin(valid_coords))
        if masks:
            melted = melted[np.logical_or.reduce(masks)]

    melted['source_short'] = melted['landmark_source'].astype(str).str.replace(r'_landmarks?$', '', regex=True)
    melted['landmark_space_format'] = melted['landmark_space'].astype(str).str.upper().replace({'NORMALIZED': 'N', 'WORLD': 'W', 'B': 'B'})
    melted['column_name'] = (
        'F' + melted['frame'].astype(str)
        + '_' + melted['source_short']
        + '_L' + melted['landmark_space_format']
        + '_KP' + melted['keypoint_id'].astype(str)
        + '_' + melted['coord']
    )

    horizontal_id_cols = [col for col in ID_COLUMNS if col != 'landmark_space']

    wide_df = melted.pivot_table(
        index=horizontal_id_cols,
        columns='column_name',
        values='value',
        aggfunc='first',
        dropna=False,
    ).reset_index()

    for col in expected_metric_cols:
        if col not in wide_df.columns:
            wide_df[col] = float('nan')

    metric_cols = [c for c in wide_df.columns if c not in horizontal_id_cols]
    ordered_metric_cols = _ordenar_columnas_horizontales(metric_cols, orden_columnas_horizontal)

    return wide_df[horizontal_id_cols + ordered_metric_cols]


def guardar_datos_extraidos(
    results_data: List[ResultItem],
    output_csv_path: str,
    result_attr_map: ResultAttrMap,
    modo_procesamiento: str,
    keypoints_extraer: Optional[Union[List[int], List[str], Dict[str, List[int]]]],
    coordenadas_extraer: Union[List[str], Dict[str, List[str]]],
    formato_salida: str = 'vertical',
    orden_columnas_horizontal: Optional[List[str]] = None,
    append: bool = False,
    input_source: Optional[str] = None,
    input_metadata: Optional[Dict[str, str]] = None,
    total_frames: Optional[int] = None,
    landmark_space: Union[str, List[str], Dict[str, Union[str, List[str]]]] = 'normalized',
    keep_models: Optional[List[str]] = None,
    unir_manos: Optional[str] = None,
    columnas_fijas: bool = False,
):
    """
    Extrae los keypoints solicitados de los resultados de múltiples modelos y los guarda en un CSV.
    `results_data` es una lista de diccionarios, cada uno con 'modelo' y 'resultado'.
    Para video, también puede incluir 'frame_idx'.
    Si se proporciona `total_frames`, se agrega como columna `total_frames` en la exportación.
    """
    if not results_data:
        return

    data_rows: List[Dict[str, Any]] = []
    is_video = (modo_procesamiento == 'video')

    for data_item in results_data:
        modelo = data_item['modelo']
        result = data_item['resultado']
        frame_idx = data_item.get('frame_idx')  # Será None para imágenes

        if not result:
            continue

        result_attrs = _normalizar_result_attrs(result_attr_map.get(modelo))
        if not result_attrs:
            print(f"Advertencia: Atributo de resultado para el modelo '{modelo}' no es válido. No se extraerán datos.")
            continue

        for attr_name in result_attrs:
            area = _obtener_area(attr_name)
            if not _debe_procesar_area(area, keep_models, keypoints_extraer, coordenadas_extraer, landmark_space):
                continue
            
            kp_area = _resolver_config_area(keypoints_extraer, area)
            coords_area = _resolver_config_area(coordenadas_extraer, area, ['X', 'Y', 'Z'])
            space_area = _resolver_config_area(landmark_space, area, 'normalized')

            landmarks_variants: List[tuple] = []
            
            space_codes_area = []
            if isinstance(space_area, list):
                if 'normalized' in space_area or 'both' in space_area: space_codes_area.append('normalized')
                if 'world' in space_area or 'both' in space_area: space_codes_area.append('world')
            else:
                if space_area in ('normalized', 'both'): space_codes_area.append('normalized')
                if space_area in ('world', 'both'): space_codes_area.append('world')
            
            space_codes_area = list(dict.fromkeys(space_codes_area))

            if 'normalized' in space_codes_area:
                landmarks_norm = getattr(result, attr_name, None)
                if landmarks_norm is not None:
                    landmarks_variants.append(('N', attr_name, landmarks_norm))

            if 'world' in space_codes_area:
                world_attr = _map_to_world_attr(attr_name)
                if world_attr:
                    landmarks_world = getattr(result, world_attr, None)
                    if landmarks_world is not None:
                        landmarks_variants.append(('W', world_attr, landmarks_world))

            for space_code, source_attr, landmark_lists in landmarks_variants:
                if landmark_lists is None:
                    continue

                for instance_idx, landmark_list in enumerate(_iterar_landmark_lists(modelo, landmark_lists)):
                    if not landmark_list:
                        continue

                    instance_id = _instance_id_estable(modelo, result, attr_name, instance_idx)
                    landmark_source = _resolver_landmark_source(modelo, result, attr_name, instance_idx, unir_manos)
                    landmarks_to_process = _landmarks_to_process(landmark_list)

                    for kp_idx, landmark in enumerate(landmarks_to_process):
                        if not _incluir_keypoint(kp_idx, kp_area):
                            continue

                        row = _crear_fila_base(
                            modelo,
                            attr_name,
                            instance_id,
                            kp_idx,
                            frame_idx,
                            is_video,
                            space_code,
                            landmark_source,
                        )
                        _agregar_coordenadas(row, landmark, coords_area)
                        data_rows.append(row)

    if not data_rows:
        data_rows = []

    data_rows = _completar_huecos_con_nan(
        data_rows,
        results_data,
        result_attr_map,
        modo_procesamiento,
        keypoints_extraer,
        coordenadas_extraer,
        landmark_space,
        keep_models,
        unir_manos,
    )

    if not data_rows:
        print("No se extrajeron datos.")
        return

    if formato_salida == 'horizontal':
        df = _to_horizontal_dataframe(
            data_rows,
            orden_columnas_horizontal,
            columnas_fijas=columnas_fijas,
            total_frames=total_frames,
            keep_models=keep_models,
            keypoints_extraer=keypoints_extraer,
            coordenadas_extraer=coordenadas_extraer,
            landmark_space_config=landmark_space,
        )
    else:
        df = _to_vertical_dataframe(data_rows, orden_columnas_horizontal)

    if input_metadata is not None:
        metadata_normalizada = {
            'participante': str(input_metadata.get('participante', '') or ''),
            'clase': str(input_metadata.get('clase', '') or ''),
            'variacion': str(input_metadata.get('variacion', '') or ''),
            'caracteristicas': str(input_metadata.get('caracteristicas', '') or ''),
        }

        for columna in ['caracteristicas', 'variacion', 'clase', 'participante']:
            df.insert(0, columna, metadata_normalizada[columna])

    if input_source is not None:
        df.insert(0, 'input_source', input_source)

    if total_frames is not None:
        posicion_columna = 1 if 'input_source' in df.columns else 0
        df.insert(posicion_columna, 'total_frames', int(total_frames))

    if append:
        file_exists = os.path.exists(output_csv_path)
        df.to_csv(output_csv_path, mode='a', header=not file_exists, index=False)
    else:
        df.to_csv(output_csv_path, index=False)

    print(f"Datos extraídos guardados en: {output_csv_path}")
