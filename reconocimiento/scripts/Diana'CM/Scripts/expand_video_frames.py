"""
Frame expansion utility for horizontal landmark CSVs.

This module reads a horizontal per-video CSV and expands each valid frame into
one row for downstream models. Each output row preserves the original
video-level metadata, adds the frame index, and stores the frame features in a
fixed column order. A summary CSV is also generated with per-video frame counts.

Usage examples (module mode):
- from Scripts.expand_video_frames import expand_frames_from_csv
- result = expand_frames_from_csv("input.csv")

Usage examples (standalone mode):
- Run this script and select the input CSV using the UI helper.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from Utils.DynamicUIInput import DynamicUIInput, UIArgument
from Utils.LandmarkParsing import LandmarkParsing, LandmarkParsingError

DEFAULT_OUTPUT_DIR = str(Path(r"C:\Users\jesus\Tesis Dev Out"))
DEFAULT_CHUNKSIZE = 2000
DEFAULT_N_JOBS = 1

SUBJECT_COLUMN_CANDIDATES: Tuple[str, ...] = (
    "participante",
    "subject",
    "subject_id",
    "sujeto_id",
    "speaker",
    "person",
    "persona",
)
CLASS_COLUMN_CANDIDATES: Tuple[str, ...] = (
    "clase",
    "class",
    "label",
    "glosa",
    "word",
    "gesture",
)
CHARACTERISTICS_COLUMN_CANDIDATES: Tuple[str, ...] = (
    "caracteristicas",
    "characteristics",
    "feature",
    "features",
)
INPUT_SOURCE_COLUMN_CANDIDATES: Tuple[str, ...] = (
    "input_source",
    "source_path",
    "source",
)
FRAME_AXIS_NAMES: Tuple[str, ...] = ("x", "y", "z")


@dataclass(slots=True)
class FrameExpansionResult:
    output_dir: Path
    output_csv_path: Path
    video_counts_path: Path
    feature_map_path: Path
    expanded_rows: int
    source_rows: int
    feature_columns: Tuple[str, ...]
    output_feature_names: Tuple[str, ...]


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    text = text.lower().strip()
    return re.sub(r"\s+", " ", text)


def _normalize_selector(values: Optional[Union[str, Sequence[str]]]) -> Optional[Tuple[str, ...]]:
    if values is None:
        return None
    if isinstance(values, str):
        values = (values,)

    normalized: List[str] = []
    seen: set[str] = set()
    for value in values:
        normalized_value = _normalize_text(value)
        if not normalized_value or normalized_value in seen:
            continue
        seen.add(normalized_value)
        normalized.append(normalized_value)

    return tuple(normalized) if normalized else None


def _normalize_class_mode(value: Optional[Union[str, object]]) -> str:
    normalized = _normalize_text(value) if value is not None else "cmv"
    if normalized in {"", "cmv", "full", "completa", "completo"}:
        return "cmv"
    if normalized in {"cm", "prefix", "prefijo", "antes del punto"}:
        return "cm"
    raise ValueError("class_mode debe ser 'cmv' o 'cm'.")


def _normalize_class_label(value: object, class_mode: str) -> str:
    normalized_value = _normalize_text(value)
    if class_mode == "cm":
        return normalized_value.split(".", 1)[0]
    return normalized_value


def _resolve_column_name(columns: Sequence[str], candidates: Sequence[str]) -> Optional[str]:
    lookup = {str(column).lower(): str(column) for column in columns}
    for candidate in candidates:
        resolved = lookup.get(candidate.lower())
        if resolved is not None:
            return resolved
    return None


def _resolve_input_source_column(columns: Sequence[str]) -> Optional[str]:
    return _resolve_column_name(columns, INPUT_SOURCE_COLUMN_CANDIDATES)


def _extract_subject_from_input_source(value: object) -> str:
    base = Path(str(value)).stem
    tokens = [token for token in re.split(r"[_\-\s.]+", base) if token]
    return _normalize_text(tokens[0]) if tokens else ""


def _extract_class_from_input_source(value: object) -> str:
    base = Path(str(value)).stem
    tokens = [token for token in re.split(r"[_\-\s.]+", base) if token]
    return _normalize_text(tokens[1]) if len(tokens) > 1 else ""


def _resolve_subject_series(df: pd.DataFrame, subject_column: Optional[str]) -> pd.Series:
    resolved = _resolve_column_name(df.columns, (subject_column,) if subject_column else SUBJECT_COLUMN_CANDIDATES)
    if resolved is not None:
        return df[resolved].map(_normalize_text)

    input_source_col = _resolve_input_source_column(df.columns)
    if input_source_col is None:
        raise ValueError(
            "No se encontro columna de sujeto. Usa subject_column o una columna input_source valida."
        )
    return df[input_source_col].map(_extract_subject_from_input_source)


def _resolve_class_series(df: pd.DataFrame, class_column: Optional[str], class_mode: str) -> pd.Series:
    resolved = _resolve_column_name(df.columns, (class_column,) if class_column else CLASS_COLUMN_CANDIDATES)
    if resolved is not None:
        return df[resolved].map(lambda value: _normalize_class_label(value, class_mode))

    input_source_col = _resolve_input_source_column(df.columns)
    if input_source_col is None:
        raise ValueError(
            "No se encontro columna de clase. Usa class_column o una columna input_source valida."
        )
    return df[input_source_col].map(
        lambda value: _normalize_class_label(_extract_class_from_input_source(value), class_mode)
    )


def _resolve_characteristics_series(df: pd.DataFrame, characteristics_column: Optional[str]) -> Optional[pd.Series]:
    resolved = _resolve_column_name(
        df.columns,
        (characteristics_column,) if characteristics_column else CHARACTERISTICS_COLUMN_CANDIDATES,
    )
    if resolved is None:
        return None
    return df[resolved].map(_normalize_text)


def _build_feature_layout(columns: Sequence[str]) -> Tuple[Tuple[str, ...], Dict[int, Tuple[str, ...]]]:
    frame_to_columns: Dict[int, List[str]] = defaultdict(list)
    feature_columns: List[str] = []

    for column in columns:
        try:
            parsed = LandmarkParsing.parse_column_metadata(column)
        except LandmarkParsingError:
            continue

        if parsed.frame_idx is None or parsed.flexible is None:
            continue
        if parsed.flexible.axis.lower() not in FRAME_AXIS_NAMES:
            continue

        frame_to_columns[int(parsed.frame_idx)].append(str(column))
        feature_columns.append(str(column))

    ordered_frame_to_columns = {
        frame_idx: tuple(frame_to_columns[frame_idx])
        for frame_idx in sorted(frame_to_columns)
        if frame_to_columns[frame_idx]
    }
    return tuple(feature_columns), ordered_frame_to_columns


def _coerce_float(value: object) -> float:
    if value is None:
        return float("nan")
    if isinstance(value, (float, int, np.floating, np.integer)):
        return float(value)

    text = str(value).strip()
    if text == "" or text.lower() in {"nan", "none", "null"}:
        return float("nan")

    try:
        return float(text)
    except Exception:
        return float("nan")


def _split_csv_list(value: object) -> Optional[Tuple[str, ...]]:
    text = str(value).strip()
    if not text or text.lower() == "all":
        return None
    parts = [piece.strip() for piece in re.split(r"[,;]+", text) if piece.strip()]
    return _normalize_selector(parts)


def _build_output_feature_names(reference_columns: Sequence[str]) -> Tuple[str, ...]:
    output_names: List[str] = []
    for column in reference_columns:
        name = re.sub(r"^f\d+_", "F0_", str(column), flags=re.IGNORECASE)
        output_names.append(name)
    return tuple(output_names)


def _build_frame_column_order(
    feature_columns_by_frame: Dict[int, Tuple[str, ...]]
) -> Tuple[int, Tuple[str, ...]]:
    if not feature_columns_by_frame:
        raise ValueError("No se detectaron columnas temporales de coordenadas para expandir frames.")

    reference_frame = sorted(feature_columns_by_frame)[0]
    reference_columns = feature_columns_by_frame[reference_frame]
    return reference_frame, reference_columns


def _expand_rows_sequential(
    selected_chunk: pd.DataFrame,
    selected_class_series: pd.Series,
    selected_characteristics_series: pd.Series,
    selected_subject_series: pd.Series,
    frame_positions_by_frame: Dict[int, Tuple[int, ...]],
    output_feature_names: Sequence[str],
    metadata_columns: Sequence[str],
    frame_idx_column: str,
    row_offset: int,
    required_indices: Optional[Sequence[int]] = None,
) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    expanded_rows: List[Dict[str, object]] = []
    video_summary_rows: List[Dict[str, object]] = []

    column_positions = {column: position for position, column in enumerate(selected_chunk.columns)}

    for row_index, row in enumerate(selected_chunk.itertuples(index=False, name=None)):
        source_row_index = row_offset + row_index
        class_value = selected_class_series.iloc[row_index]
        characteristic_value = selected_characteristics_series.iloc[row_index]
        subject_value = selected_subject_series.iloc[row_index]
        instance_id_value = row[column_positions["instance_id"]] if "instance_id" in column_positions else source_row_index
        declared_total_frames = (
            row[column_positions["total_frames"]] if "total_frames" in column_positions else len(frame_positions_by_frame)
        )

        total_detected_frames = 0
        valid_frames = 0

        for frame_idx, positions in frame_positions_by_frame.items():
            total_detected_frames += 1
            
            # Extrae los valores usando las posiciones numéricas exactas del chunk
            numeric_values = np.array([_coerce_float(row[pos]) for position in positions for pos in ([position] if isinstance(position, int) else position)], dtype=float)
            
            if numeric_values.size == 0:
                continue

            if required_indices is not None:
                if len(required_indices) > 0 and np.isnan(numeric_values[required_indices]).any():
                    continue
                elif len(required_indices) == 0 and np.isnan(numeric_values).all():
                    continue
            else:
                if np.isnan(numeric_values).all():
                    continue

            valid_frames += 1
            metadata_payload = {column: row[column_positions[column]] for column in metadata_columns}
            metadata_payload.update(
                {
                    "source_row_index": source_row_index,
                    "instance_id": instance_id_value,
                    frame_idx_column: int(frame_idx),
                    "subject": subject_value,
                    "class": class_value,
                    "caracteristicas": characteristic_value,
                    "total_frames_declared": declared_total_frames,
                }
            )
            
            # Asigna los valores usando la lista limpia de nombres de características correspondientes
            for i, name in enumerate(output_feature_names):
                if i < len(numeric_values):
                    metadata_payload[name] = numeric_values[i]

            expanded_rows.append(metadata_payload)

        video_summary_rows.append(
            {
                "source_row_index": source_row_index,
                "instance_id": instance_id_value,
                "subject": subject_value,
                "class": class_value,
                "caracteristicas": characteristic_value,
                "total_frames_detected": total_detected_frames,
                "valid_frames": valid_frames,
                "discarded_frames": total_detected_frames - valid_frames,
            }
        )

    return expanded_rows, video_summary_rows

def _expand_rows_parallel(
    selected_chunk: pd.DataFrame,
    selected_class_series: pd.Series,
    selected_characteristics_series: pd.Series,
    selected_subject_series: pd.Series,
    frame_positions_by_frame: Dict[int, Tuple[int, ...]],
    output_feature_names: Sequence[str],
    metadata_columns: Sequence[str],
    frame_idx_column: str,
    row_offset: int,
    n_jobs: int,
    required_indices: Optional[Sequence[int]] = None,
) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    def _expand_one(index_row: Tuple[int, Tuple[object, ...]]) -> Tuple[List[Dict[str, object]], Dict[str, object]]:
        row_index, row = index_row
        source_row_index = row_offset + row_index
        column_positions = {column: position for position, column in enumerate(selected_chunk.columns)}
        class_value = selected_class_series.iloc[row_index]
        characteristic_value = selected_characteristics_series.iloc[row_index]
        subject_value = selected_subject_series.iloc[row_index]
        instance_id_value = row[column_positions["instance_id"]] if "instance_id" in column_positions else source_row_index
        declared_total_frames = (
            row[column_positions["total_frames"]] if "total_frames" in column_positions else len(frame_positions_by_frame)
        )

        total_detected_frames = 0
        valid_frames = 0
        expanded_rows: List[Dict[str, object]] = []

        for frame_idx, positions in frame_positions_by_frame.items():
            total_detected_frames += 1
            numeric_values = np.array([_coerce_float(row[pos]) for position in positions for pos in ([position] if isinstance(position, int) else position)], dtype=float)
            
            if numeric_values.size == 0:
                continue

            if required_indices is not None:
                if len(required_indices) > 0 and np.isnan(numeric_values[required_indices]).any():
                    continue
                elif len(required_indices) == 0 and np.isnan(numeric_values).all():
                    continue
            else:
                if np.isnan(numeric_values).all():
                    continue

            valid_frames += 1
            metadata_payload = {column: row[column_positions[column]] for column in metadata_columns}
            metadata_payload.update(
                {
                    "source_row_index": source_row_index,
                    "instance_id": instance_id_value,
                    frame_idx_column: int(frame_idx),
                    "subject": subject_value,
                    "class": class_value,
                    "caracteristicas": characteristic_value,
                    "total_frames_declared": declared_total_frames,
                }
            )
            
            for i, name in enumerate(output_feature_names):
                if i < len(numeric_values):
                    metadata_payload[name] = numeric_values[i]

            expanded_rows.append(metadata_payload)

        summary_row = {
            "source_row_index": source_row_index,
            "instance_id": instance_id_value,
            "subject": subject_value,
            "class": class_value,
            "caracteristicas": characteristic_value,
            "total_frames_detected": total_detected_frames,
            "valid_frames": valid_frames,
            "discarded_frames": total_detected_frames - valid_frames,
        }
        return expanded_rows, summary_row

    row_iter: Iterable[Tuple[int, Tuple[object, ...]]] = enumerate(
        selected_chunk.itertuples(index=False, name=None)
    )

    expanded_rows: List[Dict[str, object]] = []
    video_summary_rows: List[Dict[str, object]] = []

    try:
        from joblib import Parallel, delayed
        results = Parallel(n_jobs=n_jobs, prefer="threads")(
            delayed(_expand_one)(item) for item in row_iter
        )
    except Exception:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=n_jobs) as executor:
            results = list(executor.map(_expand_one, row_iter))

    for expanded, summary in results:
        expanded_rows.extend(expanded)
        video_summary_rows.append(summary)

    return expanded_rows, video_summary_rows

def request_expansion_ui() -> Tuple[str, dict[str, object]]:
    ui_arguments = [
        UIArgument("selected_characteristics", "Caracteristicas (coma, o all)", str, "all"),
        UIArgument("subject_column", "Columna de sujeto (vacio = auto)", str, ""),
        UIArgument("class_column", "Columna de clase (vacio = auto)", str, ""),
        UIArgument("class_mode", "Modo de clase (cmv o cm)", str, "cmv"),
        UIArgument("characteristics_column", "Columna de caracteristicas (vacio = auto)", str, ""),
        UIArgument("required_valid_columns", "Columnas validas obligatorias (all=todas, vacio=ninguna, o texto ej: lh,rh)", str, ""),
        UIArgument("output_dir", "Carpeta de salida (vacio = auto)", str, DEFAULT_OUTPUT_DIR),
        UIArgument("output_csv_name", "Nombre del CSV de salida (vacio = auto)", str, ""),
        UIArgument("chunksize", "Tamano de chunk", int, DEFAULT_CHUNKSIZE),
        UIArgument("n_jobs", "Numero de procesos (1 = secuencial)", int, DEFAULT_N_JOBS),
    ]
    selected_file, params = DynamicUIInput.request_input(
        file_title="Seleccione el CSV horizontal para expandir frames",
        filetypes=[("CSV", "*.csv"), ("Todos los archivos", "*.*")],
        arguments=ui_arguments,
        multiple_files=False,
        offer_defaults_bypass=True,
    )
    if not selected_file or params is None:
        return "", {}
    return str(selected_file), params


def run_as_script(
    csv_path: Optional[Union[str, Path]] = None,
    selected_characteristics: Optional[Union[str, Sequence[str]]] = None,
    subject_column: Optional[str] = None,
    class_column: Optional[str] = None,
    class_mode: str = "cmv",
    characteristics_column: Optional[str] = None,
    required_valid_columns: Optional[Union[str, Sequence[str]]] = None,
    output_dir: Optional[Union[str, Path]] = None,
    output_csv_name: Optional[str] = None,
    chunksize: int = DEFAULT_CHUNKSIZE,
    n_jobs: int = DEFAULT_N_JOBS,
) -> Optional[FrameExpansionResult]:
    selected_csv = csv_path
    selected_characteristics_value = selected_characteristics
    selected_subject_column = subject_column
    selected_class_column = class_column
    selected_class_mode = class_mode
    selected_characteristics_column = characteristics_column
    selected_required_valid_columns = required_valid_columns
    selected_output_dir = output_dir
    selected_output_csv_name = output_csv_name
    selected_chunksize = chunksize
    selected_n_jobs = n_jobs

    if selected_csv is None:
        selected_file, params = request_expansion_ui()
        if not selected_file:
            print("Operacion cancelada por el usuario.")
            return None

        selected_csv = selected_file
        selected_characteristics_value = _split_csv_list(params.get("selected_characteristics", "all"))
        selected_subject_column = str(params.get("subject_column", "")).strip() or None
        selected_class_column = str(params.get("class_column", "")).strip() or None
        selected_class_mode = _normalize_class_mode(params.get("class_mode", "cmv"))
        selected_characteristics_column = str(params.get("characteristics_column", "")).strip() or None
        selected_required_valid_columns = str(params.get("required_valid_columns", "")).strip() or None
        raw_output_dir = str(params.get("output_dir", "")).strip()
        selected_output_dir = Path(raw_output_dir) if raw_output_dir else None
        selected_output_csv_name = str(params.get("output_csv_name", "")).strip() or None
        selected_chunksize = int(params.get("chunksize", DEFAULT_CHUNKSIZE))
        selected_n_jobs = int(params.get("n_jobs", DEFAULT_N_JOBS))

    result = expand_frames_from_csv(
        csv_path=selected_csv,
        selected_characteristics=selected_characteristics_value,
        subject_column=selected_subject_column,
        class_column=selected_class_column,
        class_mode=selected_class_mode,
        characteristics_column=selected_characteristics_column,
        required_valid_columns=selected_required_valid_columns,
        output_dir=selected_output_dir,
        output_csv_name=selected_output_csv_name,
        chunksize=selected_chunksize,
        n_jobs=selected_n_jobs,
    )
    _print_result(result)
    return result


def expand_frames_from_csv(
    csv_path: Union[str, Path],
    selected_characteristics: Optional[Union[str, Sequence[str]]] = None,
    subject_column: Optional[str] = None,
    class_column: Optional[str] = None,
    class_mode: str = "cmv",
    characteristics_column: Optional[str] = None,
    required_valid_columns: Optional[Union[str, Sequence[str]]] = None,
    output_dir: Optional[Union[str, Path]] = None,
    output_csv_name: Optional[str] = None,
    chunksize: int = DEFAULT_CHUNKSIZE,
    n_jobs: int = DEFAULT_N_JOBS,
) -> FrameExpansionResult:
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"No existe el CSV de entrada: {csv_path}")

    resolved_class_mode = _normalize_class_mode(class_mode)

    header = pd.read_csv(csv_path, nrows=0)
    resolved_subject_column = _resolve_column_name(
        header.columns, (subject_column,) if subject_column else SUBJECT_COLUMN_CANDIDATES
    )
    resolved_class_column = _resolve_column_name(
        header.columns, (class_column,) if class_column else CLASS_COLUMN_CANDIDATES
    )
    resolved_characteristics_column = _resolve_column_name(
        header.columns,
        (characteristics_column,) if characteristics_column else CHARACTERISTICS_COLUMN_CANDIDATES,
    )

    feature_columns, feature_columns_by_frame = _build_feature_layout(header.columns)
    if not feature_columns:
        raise ValueError("No se detectaron columnas temporales de coordenadas para expandir frames.")

    selected_characteristics_norm = _normalize_selector(selected_characteristics)

    reference_frame, reference_columns = _build_frame_column_order(feature_columns_by_frame)
    output_feature_names = _build_output_feature_names(reference_columns)

    required_indices: Optional[List[int]] = None
    if required_valid_columns is not None and required_valid_columns != "":
        if isinstance(required_valid_columns, str):
            if required_valid_columns.strip().lower() in {"all", "absolute", "absoluto"}:
                required_indices = list(range(len(output_feature_names)))
            else:
                parts = [p.strip().lower() for p in required_valid_columns.split(",") if p.strip()]
                required_indices = [
                    i for i, name in enumerate(output_feature_names)
                    if any(p in name.lower() for p in parts)
                ]
        else:
            required_indices = [
                i for i, name in enumerate(output_feature_names)
                if any(p.lower() in name.lower() for p in required_valid_columns)
            ]

    metadata_columns = [column for column in header.columns if column not in feature_columns]

    frame_idx_column = "frame_idx"
    if frame_idx_column in metadata_columns:
        frame_idx_column = "frame_idx_expanded"

    output_columns = (
        list(metadata_columns)
        + ["source_row_index", "instance_id", frame_idx_column, "subject", "class", "caracteristicas", "total_frames_declared"]
        + list(output_feature_names)
    )

    root_output_dir = Path(output_dir) if output_dir is not None else Path(DEFAULT_OUTPUT_DIR)
    run_dir = root_output_dir

    output_csv_path = run_dir / (output_csv_name or f"{csv_path.stem}_frames.csv")
    video_counts_path = run_dir / "video_counts.csv"
    feature_map_path = run_dir / "feature_map.json"

    if output_csv_path.exists():
        output_csv_path.unlink()
    frame_positions_by_frame = {
    frame_idx: tuple(header.columns.get_loc(column) for column in columns)
    for frame_idx, columns in feature_columns_by_frame.items()
}
    expanded_rows_total = 0
    source_rows_total = 0
    wrote_header = False
    video_summary_rows_all: List[Dict[str, object]] = []

    for chunk in pd.read_csv(csv_path, chunksize=max(1, int(chunksize)), low_memory=False):
        source_rows_total += len(chunk)
        subject_series = _resolve_subject_series(chunk, resolved_subject_column)
        class_series = _resolve_class_series(chunk, resolved_class_column, resolved_class_mode)
        characteristics_series = _resolve_characteristics_series(chunk, resolved_characteristics_column)

        if selected_characteristics_norm is not None:
            if characteristics_series is None:
                raise ValueError(
                    "Se pidio filtrar por caracteristicas, pero no se encontro la columna correspondiente."
                )
            mask = characteristics_series.isin(selected_characteristics_norm)
        else:
            mask = pd.Series(True, index=chunk.index)

        if not bool(mask.any()):
            continue

        selected_chunk = chunk.loc[mask].reset_index(drop=True)
        selected_subject_series = subject_series.loc[mask].reset_index(drop=True)
        selected_class_series = class_series.loc[mask].reset_index(drop=True)
        if characteristics_series is not None:
            selected_characteristics_series = characteristics_series.loc[mask].reset_index(drop=True)
        else:
            selected_characteristics_series = pd.Series([""] * len(selected_chunk))

        if selected_chunk.empty:
            continue

        frame_positions_by_frame = {
            frame_idx: tuple(selected_chunk.columns.get_loc(column) for column in columns)
            for frame_idx, columns in feature_columns_by_frame.items()
        }

        if n_jobs == 1:
            expanded_rows, video_summary_rows = _expand_rows_sequential(
                selected_chunk=selected_chunk,
                selected_class_series=selected_class_series,
                selected_characteristics_series=selected_characteristics_series,
                selected_subject_series=selected_subject_series,
                frame_positions_by_frame=frame_positions_by_frame,
                output_feature_names=output_feature_names,
                metadata_columns=metadata_columns,
                frame_idx_column=frame_idx_column,
                row_offset=source_rows_total - len(chunk),
                required_indices=required_indices,
            )
        else:
            expanded_rows, video_summary_rows = _expand_rows_parallel(
                selected_chunk=selected_chunk,
                selected_class_series=selected_class_series,
                selected_characteristics_series=selected_characteristics_series,
                selected_subject_series=selected_subject_series,
                frame_positions_by_frame=frame_positions_by_frame,
                output_feature_names=output_feature_names,
                metadata_columns=metadata_columns,
                frame_idx_column=frame_idx_column,
                row_offset=source_rows_total - len(chunk),
                n_jobs=int(n_jobs),
                required_indices=required_indices,
            )

        if expanded_rows:
            expanded_rows_total += len(expanded_rows)
            expanded_df = pd.DataFrame(expanded_rows, columns=output_columns)
            expanded_df.to_csv(output_csv_path, index=False, mode="a", header=not wrote_header)
            wrote_header = True

        video_summary_rows_all.extend(video_summary_rows)

    video_counts_df = pd.DataFrame(video_summary_rows_all)
    video_counts_df.to_csv(video_counts_path, index=False)

    feature_map = {
        "reference_frame_idx": int(reference_frame),
        "reference_columns": list(reference_columns),
        "output_feature_names": list(output_feature_names),
        "metadata_columns": list(metadata_columns),
    }
    with feature_map_path.open("w", encoding="utf-8") as file_obj:
        json.dump(feature_map, file_obj, ensure_ascii=False, indent=2)

    return FrameExpansionResult(
        output_dir=run_dir,
        output_csv_path=output_csv_path,
        video_counts_path=video_counts_path,
        feature_map_path=feature_map_path,
        expanded_rows=expanded_rows_total,
        source_rows=source_rows_total,
        feature_columns=feature_columns,
        output_feature_names=output_feature_names,
    )


def _print_result(result: FrameExpansionResult) -> None:
    print("=== Frame expansion summary ===")
    print(f"Source rows: {result.source_rows}")
    print(f"Expanded rows: {result.expanded_rows}")
    print(f"Output CSV: {result.output_csv_path}")
    print(f"Video counts: {result.video_counts_path}")
    print(f"Feature map: {result.feature_map_path}")
    print(f"Output dir: {result.output_dir}")


def main() -> int:
    result = run_as_script()
    if result is None:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
