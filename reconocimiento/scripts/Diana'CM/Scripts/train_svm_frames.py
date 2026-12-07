"""
Frame-level SVM trainer for horizontal landmark CSVs.

The script reads one horizontal CSV, filters rows by subject and
`caracteristicas`, expands each video row into valid frame examples, trains an
SVM, and saves the model plus reports. It can work as an importable module or
as a standalone script through the UI helper.

Class labels can be preserved as CMV values or collapsed to CM values by
keeping only the text before the first dot. For example, ``b-p.11`` becomes
``b-p`` in CM mode and stays unchanged in CMV mode.
"""

from __future__ import annotations

import json
import joblib
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix, f1_score, precision_score, recall_score
from sklearn.pipeline import Pipeline
from sklearn.svm import SVC
from sklearn.calibration import CalibratedClassifierCV

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from Utils.DynamicUIInput import DynamicUIInput, UIArgument
from Utils.LandmarkParsing import LandmarkParsing, LandmarkParsingError

DEFAULT_TRAIN_SUBJECT: Optional[str] = None
DEFAULT_TEST_SUBJECT: Optional[str] = None
DEFAULT_SELECTED_CHARACTERISTICS: Optional[Tuple[str, ...]] = None
DEFAULT_CHUNKSIZE = 2000
DEFAULT_UI_OUTPUT_DIR = str(Path(r"C:\Users\jesus\Tesis Dev Out"))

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
INPUT_SOURCE_COLUMN_CANDIDATES: Tuple[str, ...] = ("input_source", "source_path", "source")
FRAME_AXIS_NAMES: Tuple[str, ...] = ("x", "y", "z")


@dataclass(slots=True)
class SVMFrameTrainingResult:
    model: Pipeline
    metrics: Dict[str, object]
    output_dir: Path
    model_path: Path
    metrics_path: Path
    confusion_matrix_path: Path
    predictions_path: Path
    frame_counts_path: Path
    summary_frame_counts: pd.DataFrame
    summary_video_counts: pd.DataFrame
    train_subject: str
    test_subject: str
    class_mode: str
    selected_characteristics: Optional[Tuple[str, ...]]
    feature_columns: Tuple[str, ...]


@dataclass(slots=True)
class SVMLogoTrainingResult:
    fold_results: List[SVMFrameTrainingResult]
    metrics_summary_path: Path
    summary_df: pd.DataFrame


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
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
    text = text.strip()
    text = re.sub(r"\s+", " ", text)
    
    if class_mode == "cm":
        return text.split(".", 1)[0]
    return text


def _resolve_column_name(columns: Sequence[str], candidates: Sequence[str]) -> Optional[str]:
    lookup = {str(column).lower(): str(column) for column in columns}
    for candidate in candidates:
        resolved = lookup.get(candidate.lower())
        if resolved is not None:
            return resolved
    return None


def _resolve_column_from_candidates(columns: Sequence[str], candidates: Sequence[str]) -> Optional[str]:
    return _resolve_column_name(columns, candidates)


def _resolve_input_source_column(columns: Sequence[str]) -> Optional[str]:
    return _resolve_column_from_candidates(columns, INPUT_SOURCE_COLUMN_CANDIDATES)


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


def _resolve_selected_subjects(
    available_subjects: Sequence[str],
    train_subject: Optional[str],
    test_subject: Optional[str],
) -> Tuple[str, str]:
    normalized_available = sorted({subject for subject in (_normalize_text(value) for value in available_subjects) if subject})
    if not normalized_available:
        raise ValueError("No se detectaron sujetos despues del filtrado aplicado.")

    normalized_train = _normalize_text(train_subject) if train_subject is not None else None
    normalized_test = _normalize_text(test_subject) if test_subject is not None else None

    if normalized_train == "all" or normalized_test == "all":
        ret_train = "all" if normalized_train == "all" else (normalized_train or "all")
        ret_test = "all" if normalized_test == "all" else (normalized_test or "all")
        
        if ret_train != "all" and ret_train not in normalized_available:
            raise ValueError(
                f"El sujeto de entrenamiento {train_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        if ret_test != "all" and ret_test not in normalized_available:
            raise ValueError(
                f"El sujeto de inferencia {test_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        return ret_train, ret_test

    if normalized_train is not None and normalized_test is not None:
        if normalized_train == normalized_test:
            raise ValueError("El sujeto de entrenamiento y el de inferencia no pueden ser el mismo.")
        if normalized_train not in normalized_available:
            raise ValueError(
                f"El sujeto de entrenamiento {train_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        if normalized_test not in normalized_available:
            raise ValueError(
                f"El sujeto de inferencia {test_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        return normalized_train, normalized_test

    if normalized_train is not None:
        if normalized_train not in normalized_available:
            raise ValueError(
                f"El sujeto de entrenamiento {train_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        remaining = [subject for subject in normalized_available if subject != normalized_train]
        if len(remaining) != 1:
            raise ValueError(
                f"No se pudo inferir un unico sujeto de prueba. Sujetos disponibles: {normalized_available}"
            )
        return normalized_train, remaining[0]

    if normalized_test is not None:
        if normalized_test not in normalized_available:
            raise ValueError(
                f"El sujeto de inferencia {test_subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        remaining = [subject for subject in normalized_available if subject != normalized_test]
        if len(remaining) != 1:
            raise ValueError(
                f"No se pudo inferir un unico sujeto de entrenamiento. Sujetos disponibles: {normalized_available}"
            )
        return remaining[0], normalized_test

    if len(normalized_available) == 2:
        return normalized_available[0], normalized_available[1]

    raise ValueError(
        "Hay mas de dos sujetos disponibles y no se indicaron TRAIN_SUBJECT / TEST_SUBJECT. "
        f"Sujetos detectados: {normalized_available}"
    )


def _resolve_single_subject(
    available_subjects: Sequence[str],
    subject: Optional[str],
    role_label: str,
) -> str:
    normalized_available = sorted({subject for subject in (_normalize_text(value) for value in available_subjects) if subject})
    if not normalized_available:
        raise ValueError(f"No se detectaron sujetos despues del filtrado aplicado para el conjunto de {role_label}.")

    normalized_subject = _normalize_text(subject) if subject is not None else None
    if normalized_subject == "all":
        return "all"

    if normalized_subject is not None:
        if normalized_subject not in normalized_available:
            raise ValueError(
                f"El sujeto de {role_label} {subject!r} no existe despues del filtrado. Disponibles: {normalized_available}"
            )
        return normalized_subject

    if len(normalized_available) == 1:
        return normalized_available[0]

    raise ValueError(
        f"No se pudo inferir un unico sujeto de {role_label}. Sujetos disponibles: {normalized_available}"
    )


def _build_feature_layout(columns: Sequence[str]) -> Tuple[Tuple[str, ...], Dict[int, Tuple[str, ...]]]:
    frame_to_columns: Dict[int, List[str]] = defaultdict(list)
    feature_columns: List[str] = []

    for column in columns:
        col_str = str(column)
        
        # 1. Intentar parsear como landmark raw (x, y, z)
        try:
            parsed = LandmarkParsing.parse_column_metadata(col_str)
            if parsed.frame_idx is not None and parsed.flexible is not None:
                if parsed.flexible.axis.lower() in FRAME_AXIS_NAMES:
                    frame_to_columns[int(parsed.frame_idx)].append(col_str)
                    feature_columns.append(col_str)
                    continue
        except LandmarkParsingError:
            pass

        # 2. Intentar parsear como feature extraida (angle_, inter_)
        match = re.search(r'(?:f|frame)_?(\d+)_.*(?:angle_|inter_)', col_str, flags=re.IGNORECASE)
        if match:
            frame_idx = int(match.group(1))
            frame_to_columns[frame_idx].append(col_str)
            feature_columns.append(col_str)

    ordered_frame_to_columns = {
        frame_idx: tuple(frame_to_columns[frame_idx])
        for frame_idx in sorted(frame_to_columns)
        if frame_to_columns[frame_idx]
    }
    return tuple(feature_columns), ordered_frame_to_columns


def _collect_examples_for_subject(
    csv_path: Path,
    all_columns: Sequence[str],
    feature_columns: Tuple[str, ...],
    feature_columns_by_frame: Dict[int, Tuple[str, ...]],
    subject_column: Optional[str],
    class_column: Optional[str],
    class_mode: str,
    characteristics_column: Optional[str],
    selected_characteristics: Optional[Tuple[str, ...]],
    resolved_subject: str,
    chunksize: int,
) -> Tuple[List[List[float]], List[str], List[Dict[str, object]], List[Dict[str, object]]]:
    missing_feature_columns = [column for column in feature_columns if column not in all_columns]
    if missing_feature_columns:
        raise ValueError(
            f"El CSV {csv_path} no contiene todas las columnas temporales requeridas. Faltan: {missing_feature_columns}"
        )

    input_source_column = _resolve_input_source_column(all_columns)
    required_usecols: List[str] = []
    for column in [subject_column, class_column, characteristics_column, input_source_column, "instance_id", "total_frames"]:
        if column is not None and column in all_columns and column not in required_usecols:
            required_usecols.append(column)
    for column in feature_columns:
        if column not in required_usecols:
            required_usecols.append(column)

    collected_x_rows: List[List[float]] = []
    collected_y_rows: List[str] = []
    collected_frame_meta_rows: List[Dict[str, object]] = []
    collected_video_summary_rows: List[Dict[str, object]] = []

    row_offset = 0
    for chunk in pd.read_csv(csv_path, usecols=required_usecols, chunksize=max(1, int(chunksize)), low_memory=False):
        subject_series = _resolve_subject_series(chunk, subject_column)
        class_series = _resolve_class_series(chunk, class_column, class_mode)
        characteristics_series = _resolve_characteristics_series(chunk, characteristics_column)

        if selected_characteristics is not None:
            if characteristics_series is None:
                raise ValueError(
                    "Se pidio filtrar por caracteristicas, pero no se encontro la columna correspondiente."
                )
            characteristic_mask = characteristics_series.isin(selected_characteristics)
        else:
            characteristic_mask = pd.Series(True, index=chunk.index)

        if resolved_subject == "all":
            selected_mask = characteristic_mask
        else:
            selected_mask = subject_series.isin((_normalize_text(resolved_subject),)) & characteristic_mask
            
        if not bool(selected_mask.any()):
            row_offset += len(chunk)
            continue

        selected_chunk = chunk.loc[selected_mask].reset_index(drop=True)
        selected_subject_series = subject_series.loc[selected_mask].reset_index(drop=True)
        selected_class_series = class_series.loc[selected_mask].reset_index(drop=True)
        selected_characteristics_series = (
            characteristics_series.loc[selected_mask].reset_index(drop=True)
            if characteristics_series is not None
            else pd.Series([""] * len(selected_chunk))
        )

        column_positions = {column: position for position, column in enumerate(selected_chunk.columns)}
        frame_positions_by_frame = {
            frame_idx: tuple(column_positions[column] for column in columns if column in column_positions)
            for frame_idx, columns in feature_columns_by_frame.items()
        }

        for row_index, row in enumerate(selected_chunk.itertuples(index=False, name=None)):
            subject_value = selected_subject_series.iloc[row_index]
            class_value = selected_class_series.iloc[row_index]
            characteristic_value = selected_characteristics_series.iloc[row_index]
            source_row_index = row_offset + row_index
            instance_id_value = row[column_positions["instance_id"]] if "instance_id" in column_positions else source_row_index
            declared_total_frames = row[column_positions["total_frames"]] if "total_frames" in column_positions else len(feature_columns_by_frame)

            valid_frames = 0
            total_detected_frames = 0

            for frame_idx, positions in frame_positions_by_frame.items():
                total_detected_frames += 1
                numeric_values = np.array([_coerce_float(row[position]) for position in positions], dtype=float)
                if numeric_values.size == 0 or not np.isfinite(numeric_values).all():
                    continue

                valid_frames += 1
                collected_x_rows.append(numeric_values.tolist())
                collected_y_rows.append(class_value)
                collected_frame_meta_rows.append(
                    {
                        "source_row_index": source_row_index,
                        "instance_id": instance_id_value,
                        "frame_idx": int(frame_idx),
                        "subject": subject_value,
                        "class": class_value,
                        "caracteristicas": characteristic_value,
                        "total_frames_declared": declared_total_frames,
                    }
                )

            collected_video_summary_rows.append(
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

        row_offset += len(chunk)

    return collected_x_rows, collected_y_rows, collected_frame_meta_rows, collected_video_summary_rows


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


def _train_pipeline(x_train: np.ndarray, y_train: np.ndarray, probability: bool = False) -> Pipeline:
    svc_estimator = SVC(
 
        kernel="poly",
        C=4.5,
        degree=4,
        gamma='scale',
        coef0=1.1,

        # kernel="poly",
        # C=1,
        # degree=3,
        # gamma='scale',
        # coef0=0.0,

        # kernel="rbf",
        # C=1,
        # degree=3,
        # gamma='scale',
        # coef0=0.0,

        random_state=42,
        cache_size=2000,
        # El parámetro class_weight='balanced'
        # En lugar de asignar la misma importancia a todas las clases durante el entrenamiento,
        # este ajuste permite que el modelo preste más atención a las clases minoritarias.
        # Esto es especialmente valioso en tareas de clasificación donde los datos pueden estar desbalanceados
        # (es decir, algunas clases tienen significativamente más ejemplos que otras), ayudando a mejorar el rendimiento general.
        class_weight='balanced',
    )
    
    estimator = CalibratedClassifierCV(svc_estimator, ensemble=True, n_jobs=20) if probability else svc_estimator

    pipeline = Pipeline(
        steps=[
            (
                "svm",
                estimator,
            ),
        ]
    )
    pipeline.fit(x_train, y_train)
    return pipeline


def _build_prediction_frame(
    y_true: Sequence[str],
    y_pred: Sequence[str],
    meta_df: pd.DataFrame,
    y_prob: Optional[np.ndarray] = None,
    classes: Optional[Sequence[str]] = None,
) -> pd.DataFrame:
    prediction_df = meta_df.copy().reset_index(drop=True)
    prediction_df["y_true"] = list(y_true)
    prediction_df["y_pred"] = list(y_pred)
    prediction_df["correct"] = prediction_df["y_true"] == prediction_df["y_pred"]

    if y_prob is not None and classes is not None:
        top_k = min(5, len(classes))
        if top_k > 0:
            top_indices = np.argsort(y_prob, axis=1)[:, -top_k:][:, ::-1]
            
            for k in range(top_k):
                y_pred_col = []
                y_prob_col = []
                for i, indices in enumerate(top_indices):
                    y_pred_col.append(classes[indices[k]])
                    y_prob_col.append(y_prob[i, indices[k]])
                    
                prediction_df[f"y_pred_top{k+1}"] = y_pred_col
                prediction_df[f"y_prob_top{k+1}"] = y_prob_col

    return prediction_df


def _save_confusion_matrix_heatmap(
    matrix: np.ndarray,
    labels: Sequence[str],
    output_path: Path,
) -> None:
    fig_width = max(6.0, 0.9 * len(labels) + 4.0)
    fig_height = max(5.0, 0.8 * len(labels) + 3.0)
    fig, ax = plt.subplots(figsize=(fig_width, fig_height))
    image = ax.imshow(matrix, interpolation="nearest", cmap="Blues")
    ax.figure.colorbar(image, ax=ax)
    ax.set(
        xticks=np.arange(len(labels)),
        yticks=np.arange(len(labels)),
        xticklabels=labels,
        yticklabels=labels,
        ylabel="Clase real",
        xlabel="Clase predicha",
        title="Matriz de confusión",
    )
    plt.setp(ax.get_xticklabels(), rotation=45, ha="right", rotation_mode="anchor")

    threshold = float(matrix.max()) / 2.0 if matrix.size else 0.0
    for row_index in range(matrix.shape[0]):
        for col_index in range(matrix.shape[1]):
            value = int(matrix[row_index, col_index])
            ax.text(
                col_index,
                row_index,
                format(value, "d"),
                ha="center",
                va="center",
                color="white" if value > threshold else "black",
            )

    fig.tight_layout()
    fig.savefig(output_path, dpi=200, bbox_inches="tight")
    plt.close(fig)


def _split_csv_list(value: object) -> Optional[Tuple[str, ...]]:
    text = str(value).strip()
    if not text or text.lower() == "all":
        return None
    parts = [piece.strip() for piece in re.split(r"[,;]+", text) if piece.strip()]
    return _normalize_selector(parts)


def request_training_ui() -> Tuple[str, dict[str, object]]:
    ui_arguments = [
        UIArgument("run_logo_cv", "Realizar Leave-One-Group-Out CV (True/False)", bool, False),
        UIArgument("probability", "Activar probabilidad en SVC (True/False)", bool, False),
        UIArgument("train_subject", "Sujeto para entrenar (vacío = auto, 'all' = todos)", str, ""),
        UIArgument("test_subject", "Sujeto para inferir (vacío = auto, 'all' = todos)", str, ""),
        UIArgument("test_csv_path", "CSV de prueba (vacío = mismo archivo)", str, ""),
        UIArgument("selected_characteristics", "Caracteristicas (coma, o all)", str, "all"),
        UIArgument("subject_column", "Columna de sujeto (vacío = auto)", str, ""),
        UIArgument("class_column", "Columna de clase (vacío = auto)", str, ""),
        UIArgument("class_mode", "Modo de clase (cmv o cm)", str, "cmv"),
        UIArgument("characteristics_column", "Columna de caracteristicas (vacío = auto)", str, ""),
        UIArgument("output_dir", "Carpeta de salida (vacío = auto)", str, DEFAULT_UI_OUTPUT_DIR),
        UIArgument("chunksize", "Tamano de chunk", int, DEFAULT_CHUNKSIZE),
    ]
    selected_file, params = DynamicUIInput.request_input(
        file_title="Seleccione el CSV horizontal para entrenar el SVM",
        filetypes=[("CSV", "*.csv"), ("Todos los archivos", "*.*")],
        arguments=ui_arguments,
        multiple_files=False,
        offer_defaults_bypass=True,
    )
    if not selected_file or params is None:
        return "", {}
    return str(selected_file), params


def _scan_metadata(
    csv_path: Path,
    subject_column: Optional[str],
    class_column: Optional[str],
    class_mode: str,
    characteristics_column: Optional[str],
    selected_characteristics: Optional[Tuple[str, ...]],
    chunksize: int,
) -> Tuple[pd.DataFrame, List[str]]:
    header = pd.read_csv(csv_path, nrows=0)
    usecols: List[str] = []
    for column in [subject_column, class_column, characteristics_column, _resolve_input_source_column(header.columns), "instance_id", "total_frames"]:
        if column is not None and column in header.columns and column not in usecols:
            usecols.append(column)

    if not usecols:
        raise ValueError("No se pudieron resolver columnas de metadatos para el CSV de entrada.")

    collected_rows: List[pd.DataFrame] = []
    for chunk in pd.read_csv(csv_path, usecols=usecols, chunksize=max(1, int(chunksize)), low_memory=False):
        subject_series = _resolve_subject_series(chunk, subject_column)
        class_series = _resolve_class_series(chunk, class_column, class_mode)
        characteristics_series = _resolve_characteristics_series(chunk, characteristics_column)

        if selected_characteristics is not None:
            if characteristics_series is None:
                raise ValueError(
                    "Se pidio filtrar por caracteristicas, pero no se encontro la columna correspondiente."
                )
            mask = characteristics_series.isin(selected_characteristics)
            chunk = chunk.loc[mask].copy()
            subject_series = subject_series.loc[mask]
            class_series = class_series.loc[mask]
            characteristics_series = characteristics_series.loc[mask]

        if chunk.empty:
            continue

        metadata_frame = pd.DataFrame(
            {
                "subject": subject_series.reset_index(drop=True),
                "class": class_series.reset_index(drop=True),
                "caracteristicas": characteristics_series.reset_index(drop=True) if characteristics_series is not None else "",
            }
        )
        collected_rows.append(metadata_frame)

    if not collected_rows:
        return pd.DataFrame(columns=["subject", "class", "caracteristicas"]), []

    metadata = pd.concat(collected_rows, ignore_index=True)
    available_subjects = sorted({value for value in metadata["subject"].dropna().astype(str).tolist() if value})
    return metadata, available_subjects


def run_as_script(
    csv_path: Optional[Union[str, Path]] = None,
    test_csv_path: Optional[Union[str, Path]] = None,
    train_subject: Optional[str] = None,
    test_subject: Optional[str] = None,
    selected_characteristics: Optional[Union[str, Sequence[str]]] = None,
    subject_column: Optional[str] = None,
    class_column: Optional[str] = None,
    class_mode: str = "cmv",
    characteristics_column: Optional[str] = None,
    output_dir: Optional[Union[str, Path]] = None,
    chunksize: int = DEFAULT_CHUNKSIZE,
    run_logo_cv: bool = False,
    probability: bool = False,
) -> Optional[Union[SVMFrameTrainingResult, SVMLogoTrainingResult]]:
    selected_csv = csv_path
    selected_test_csv = test_csv_path
    selected_train_subject = train_subject
    selected_test_subject = test_subject
    selected_output_dir = output_dir
    selected_subject_column = subject_column
    selected_class_column = class_column
    selected_class_mode = class_mode
    selected_characteristics_column = characteristics_column
    selected_chunksize = chunksize
    selected_characteristics_value = selected_characteristics
    selected_run_logo_cv = run_logo_cv
    selected_probability = probability

    if selected_csv is None:
        selected_file, params = request_training_ui()
        if not selected_file:
            print("Operacion cancelada por el usuario.")
            return None

        selected_csv = selected_file
        selected_run_logo_cv = bool(params.get("run_logo_cv", False))
        selected_probability = bool(params.get("probability", False))
        selected_train_subject = str(params.get("train_subject", "")).strip() or None
        selected_test_subject = str(params.get("test_subject", "")).strip() or None
        raw_test_csv_path = str(params.get("test_csv_path", "")).strip()
        selected_test_csv = Path(raw_test_csv_path) if raw_test_csv_path else None
        selected_characteristics_value = _split_csv_list(params.get("selected_characteristics", "all"))
        selected_subject_column = str(params.get("subject_column", "")).strip() or None
        selected_class_column = str(params.get("class_column", "")).strip() or None
        selected_class_mode = _normalize_class_mode(params.get("class_mode", "cmv"))
        selected_characteristics_column = str(params.get("characteristics_column", "")).strip() or None
        raw_output_dir = str(params.get("output_dir", "")).strip()
        selected_output_dir = Path(raw_output_dir) if raw_output_dir else None
        selected_chunksize = int(params.get("chunksize", DEFAULT_CHUNKSIZE))

    if selected_run_logo_cv:
        if selected_test_csv is not None:
            print("Advertencia: Se indicó CSV de prueba pero LOGO CV lo ignora (usa el mismo archivo).")
        result = run_logo_cross_validation(
            csv_path=selected_csv,
            selected_characteristics=selected_characteristics_value,
            subject_column=selected_subject_column,
            class_column=selected_class_column,
            class_mode=selected_class_mode,
            characteristics_column=selected_characteristics_column,
            output_dir=selected_output_dir,
            chunksize=selected_chunksize,
            probability=selected_probability,
        )
        return result
    else:
        result = train_svm_from_csv(
            csv_path=selected_csv,
            test_csv_path=selected_test_csv,
            train_subject=selected_train_subject,
            test_subject=selected_test_subject,
            selected_characteristics=selected_characteristics_value,
            subject_column=selected_subject_column,
            class_column=selected_class_column,
            class_mode=selected_class_mode,
            characteristics_column=selected_characteristics_column,
            output_dir=selected_output_dir,
            chunksize=selected_chunksize,
            probability=selected_probability,
        )
        _print_result(result)
        return result


def train_svm_from_csv(
    csv_path: Union[str, Path],
    test_csv_path: Optional[Union[str, Path]] = None,
    train_subject: Optional[str] = None,
    test_subject: Optional[str] = None,
    selected_characteristics: Optional[Union[str, Sequence[str]]] = None,
    subject_column: Optional[str] = None,
    class_column: Optional[str] = None,
    class_mode: str = "cmv",
    characteristics_column: Optional[str] = None,
    output_dir: Optional[Union[str, Path]] = None,
    chunksize: int = DEFAULT_CHUNKSIZE,
    probability: bool = False,
) -> SVMFrameTrainingResult:
    csv_path = Path(csv_path)
    test_csv_path = Path(test_csv_path) if test_csv_path is not None else None
    if not csv_path.exists():
        raise FileNotFoundError(f"No existe el CSV de entrada: {csv_path}")
    if test_csv_path is not None and not test_csv_path.exists():
        raise FileNotFoundError(f"No existe el CSV de prueba: {test_csv_path}")

    resolved_class_mode = _normalize_class_mode(class_mode)

    header = pd.read_csv(csv_path, nrows=0)
    resolved_subject_column = _resolve_column_from_candidates(
        header.columns, (subject_column,) if subject_column else SUBJECT_COLUMN_CANDIDATES
    )
    resolved_class_column = _resolve_column_from_candidates(
        header.columns, (class_column,) if class_column else CLASS_COLUMN_CANDIDATES
    )
    resolved_characteristics_column = _resolve_column_from_candidates(
        header.columns,
        (characteristics_column,) if characteristics_column else CHARACTERISTICS_COLUMN_CANDIDATES,
    )

    feature_columns, feature_columns_by_frame = _build_feature_layout(header.columns)
    if not feature_columns:
        raise ValueError("No se detectaron columnas temporales de coordenadas para entrenar el SVM.")

    selected_characteristics_norm = _normalize_selector(selected_characteristics)

    train_metadata, available_subjects = _scan_metadata(
        csv_path=csv_path,
        subject_column=resolved_subject_column,
        class_column=resolved_class_column,
        class_mode=resolved_class_mode,
        characteristics_column=resolved_characteristics_column,
        selected_characteristics=selected_characteristics_norm,
        chunksize=chunksize,
    )

    if train_metadata.empty:
        raise ValueError("No quedaron filas de metadata despues del filtrado aplicado.")

    if test_csv_path is None:
        resolved_train_subject, resolved_test_subject = _resolve_selected_subjects(
            available_subjects=available_subjects,
            train_subject=train_subject,
            test_subject=test_subject,
        )
        train_source_csv = csv_path
        test_source_csv = csv_path
        test_header = header
    else:
        test_header = pd.read_csv(test_csv_path, nrows=0)
        test_feature_columns, _ = _build_feature_layout(test_header.columns)
        if set(feature_columns) != set(test_feature_columns):
            raise ValueError(
                "El CSV de prueba debe tener las mismas columnas temporales que el CSV de entrenamiento."
            )

        test_metadata, test_available_subjects = _scan_metadata(
            csv_path=test_csv_path,
            subject_column=resolved_subject_column,
            class_column=resolved_class_column,
            class_mode=resolved_class_mode,
            characteristics_column=resolved_characteristics_column,
            selected_characteristics=selected_characteristics_norm,
            chunksize=chunksize,
        )
        if test_metadata.empty:
            raise ValueError("No quedaron filas de metadata en el CSV de prueba despues del filtrado aplicado.")

        resolved_train_subject = _resolve_single_subject(available_subjects, train_subject, "entrenamiento")
        resolved_test_subject = _resolve_single_subject(test_available_subjects, test_subject, "prueba")
        train_source_csv = csv_path
        test_source_csv = test_csv_path

    train_x_rows, train_y_rows, train_frame_meta_rows, train_video_summary_rows = _collect_examples_for_subject(
        csv_path=train_source_csv,
        all_columns=header.columns,
        feature_columns=feature_columns,
        feature_columns_by_frame=feature_columns_by_frame,
        subject_column=resolved_subject_column,
        class_column=resolved_class_column,
        class_mode=resolved_class_mode,
        characteristics_column=resolved_characteristics_column,
        selected_characteristics=selected_characteristics_norm,
        resolved_subject=resolved_train_subject,
        chunksize=chunksize,
    )
    test_x_rows, test_y_rows, test_frame_meta_rows, test_video_summary_rows = _collect_examples_for_subject(
        csv_path=test_source_csv,
        all_columns=test_header.columns,
        feature_columns=feature_columns,
        feature_columns_by_frame=feature_columns_by_frame,
        subject_column=resolved_subject_column,
        class_column=resolved_class_column,
        class_mode=resolved_class_mode,
        characteristics_column=resolved_characteristics_column,
        selected_characteristics=selected_characteristics_norm,
        resolved_subject=resolved_test_subject,
        chunksize=chunksize,
    )

    if not train_x_rows:
        raise ValueError(f"No quedaron ejemplos para entrenamiento en el sujeto {resolved_train_subject!r}.")
    if not test_x_rows:
        raise ValueError(f"No quedaron ejemplos para inferencia en el sujeto {resolved_test_subject!r}.")

    x_train = np.asarray(train_x_rows, dtype=float)
    y_train = np.asarray(train_y_rows, dtype=str)
    x_test = np.asarray(test_x_rows, dtype=float)
    y_test = np.asarray(test_y_rows, dtype=str)
    test_meta = pd.DataFrame(test_frame_meta_rows).reset_index(drop=True)

    if len(np.unique(y_train)) < 2:
        raise ValueError("El conjunto de entrenamiento quedo con una sola clase; no se puede ajustar el SVM.")

    model = _train_pipeline(x_train, y_train, probability=probability)
    y_pred = model.predict(x_test)
    
    y_prob = None
    if probability:
        y_prob = model.predict_proba(x_test)

    labels = sorted({str(label) for label in np.unique(np.concatenate([y_train, y_test]))})
    
    top_k_metrics = {}
    if y_prob is not None:
        for k in [2, 3, 4, 5]:
            if len(model.classes_) >= k:
                top_k_indices = np.argsort(y_prob, axis=1)[:, -k:]
                y_pred_top_k_eff = list(y_pred)
                correct_in_top_k = 0
                for i, true_label in enumerate(y_test):
                    true_idx = np.where(model.classes_ == true_label)[0]
                    if len(true_idx) > 0 and true_idx[0] in top_k_indices[i]:
                        correct_in_top_k += 1
                        y_pred_top_k_eff[i] = true_label
                
                top_k_metrics[f"top{k}_accuracy"] = float(correct_in_top_k) / len(y_test) if len(y_test) > 0 else 0.0
                top_k_metrics[f"top{k}_precision_macro"] = float(precision_score(y_test, y_pred_top_k_eff, average="macro", zero_division=0))
                top_k_metrics[f"top{k}_recall_macro"] = float(recall_score(y_test, y_pred_top_k_eff, average="macro", zero_division=0))
                top_k_metrics[f"top{k}_macro_f1"] = float(f1_score(y_test, y_pred_top_k_eff, average="macro", zero_division=0))
                top_k_metrics[f"top{k}_weighted_f1"] = float(f1_score(y_test, y_pred_top_k_eff, average="weighted", zero_division=0))
            else:
                top_k_metrics[f"top{k}_accuracy"] = None
                top_k_metrics[f"top{k}_precision_macro"] = None
                top_k_metrics[f"top{k}_recall_macro"] = None
                top_k_metrics[f"top{k}_macro_f1"] = None
                top_k_metrics[f"top{k}_weighted_f1"] = None
    else:
        for k in [2, 3, 4, 5]:
            top_k_metrics[f"top{k}_accuracy"] = None
            top_k_metrics[f"top{k}_precision_macro"] = None
            top_k_metrics[f"top{k}_recall_macro"] = None
            top_k_metrics[f"top{k}_macro_f1"] = None
            top_k_metrics[f"top{k}_weighted_f1"] = None

    precision_macro = float(precision_score(y_test, y_pred, average="macro", zero_division=0))
    precision_weighted = float(precision_score(y_test, y_pred, average="weighted", zero_division=0))
    recall_macro = float(recall_score(y_test, y_pred, average="macro", zero_division=0))
    recall_weighted = float(recall_score(y_test, y_pred, average="weighted", zero_division=0))

    confusion_matrix_values = confusion_matrix(y_test, y_pred, labels=labels)

    train_counts_vals = list(Counter(y_train).values())
    if train_counts_vals:
        train_examples_min = int(np.min(train_counts_vals))
        train_examples_max = int(np.max(train_counts_vals))
        train_examples_std = float(np.std(train_counts_vals))
    else:
        train_examples_min = 0
        train_examples_max = 0
        train_examples_std = 0.0

    test_counts_vals = list(Counter(y_test).values())
    if test_counts_vals:
        test_examples_min = int(np.min(test_counts_vals))
        test_examples_max = int(np.max(test_counts_vals))
        test_examples_std = float(np.std(test_counts_vals))
    else:
        test_examples_min = 0
        test_examples_max = 0
        test_examples_std = 0.0

    metrics: Dict[str, object] = {
        "accuracy": float(accuracy_score(y_test, y_pred)),
        **top_k_metrics,
        "precision_macro": precision_macro,
        "precision_weighted": precision_weighted,
        "recall_macro": recall_macro,
        "recall_weighted": recall_weighted,
        "macro_f1": float(f1_score(y_test, y_pred, average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(y_test, y_pred, average="weighted", zero_division=0)),
        "classes": labels,
        "train_subject": resolved_train_subject,
        "test_subject": resolved_test_subject,
        "class_mode": resolved_class_mode,
        "selected_characteristics": list(selected_characteristics_norm) if selected_characteristics_norm is not None else None,
        "train_examples": int(len(x_train)),
        "train_examples_min": train_examples_min,
        "train_examples_max": train_examples_max,
        "train_examples_std": train_examples_std,
        "test_examples": int(len(x_test)),
        "test_examples_min": test_examples_min,
        "test_examples_max": test_examples_max,
        "test_examples_std": test_examples_std,
        "total_real_examples": int(len(x_train) + len(x_test)),
        "train_class_counts": Counter(y_train).most_common(),
        "test_class_counts": Counter(y_test).most_common(),
        "confusion_matrix": confusion_matrix_values.tolist(),
        "classification_report": classification_report(y_test, y_pred, zero_division=0),
    }

    root_output_dir = Path(output_dir) if output_dir is not None else Path(DEFAULT_UI_OUTPUT_DIR)
    root_output_dir.mkdir(parents=True, exist_ok=True)

    if test_csv_path is None:
        run_name = f"{csv_path.stem}__train-{resolved_train_subject}__test-{resolved_test_subject}"
    else:
        run_name = (
            f"{csv_path.stem}__vs__{test_csv_path.stem}"
            f"__train-{resolved_train_subject}__test-{resolved_test_subject}"
        )
    if selected_characteristics_norm is not None:
        characteristics_suffix = "-".join(selected_characteristics_norm)
        run_name = f"{run_name}__char-{characteristics_suffix}"
    run_name = f"{run_name}__class-{resolved_class_mode}"

    run_dir = root_output_dir / "svm_frame_training" / run_name
    run_dir.mkdir(parents=True, exist_ok=True)

    model_path = run_dir / "model.joblib"
    metrics_path = run_dir / "metrics.json"
    confusion_matrix_path = run_dir / "confusion_matrix_heatmap.png"
    predictions_path = run_dir / "predictions.csv"
    frame_counts_path = run_dir / "video_counts.csv"

    joblib.dump(model, model_path)

    prediction_df = _build_prediction_frame(y_test, y_pred, test_meta, y_prob=y_prob, classes=model.classes_)
    prediction_df.to_csv(predictions_path, index=False)

    _save_confusion_matrix_heatmap(confusion_matrix_values, labels, confusion_matrix_path)

    video_counts_df = pd.concat(
        [
            pd.DataFrame(train_video_summary_rows),
            pd.DataFrame(test_video_summary_rows),
        ],
        ignore_index=True,
    )
    video_counts_df.to_csv(frame_counts_path, index=False)

    metrics_to_save = dict(metrics)
    metrics_to_save["confusion_matrix_labels"] = labels
    with metrics_path.open("w", encoding="utf-8") as file_obj:
        json.dump(metrics_to_save, file_obj, ensure_ascii=False, indent=2)

    summary_frame_counts = pd.concat(
        [
            pd.DataFrame(train_frame_meta_rows),
            pd.DataFrame(test_frame_meta_rows),
        ],
        ignore_index=True,
    )
    summary_video_counts = video_counts_df

    return SVMFrameTrainingResult(
        model=model,
        metrics=metrics,
        output_dir=run_dir,
        model_path=model_path,
        metrics_path=metrics_path,
        confusion_matrix_path=confusion_matrix_path,
        predictions_path=predictions_path,
        frame_counts_path=frame_counts_path,
        summary_frame_counts=summary_frame_counts,
        summary_video_counts=summary_video_counts,
        train_subject=resolved_train_subject,
        test_subject=resolved_test_subject,
        selected_characteristics=selected_characteristics_norm,
        feature_columns=feature_columns,
        class_mode=resolved_class_mode,
    )


def _print_result(result: SVMFrameTrainingResult) -> None:
    print("=== SVM frame training summary ===")
    print(f"Train subject: {result.train_subject}")
    print(f"Test subject: {result.test_subject}")
    print(f"Class mode: {result.class_mode}")
    print(f"Selected characteristics: {result.selected_characteristics if result.selected_characteristics is not None else 'all'}")
    print(f"Real training examples: {int(result.metrics['train_examples'])} (min: {result.metrics['train_examples_min']}, max: {result.metrics['train_examples_max']}, std: {result.metrics['train_examples_std']:.2f})")
    print(f"Real test examples: {int(result.metrics['test_examples'])} (min: {result.metrics['test_examples_min']}, max: {result.metrics['test_examples_max']}, std: {result.metrics['test_examples_std']:.2f})")
    print(f"Total real examples: {int(result.metrics['total_real_examples'])}")
    print(f"Accuracy: {result.metrics['accuracy']:.4f}")
    print(f"Precision macro: {result.metrics['precision_macro']:.4f}")
    print(f"Recall macro: {result.metrics['recall_macro']:.4f}")
    print(f"Macro F1: {result.metrics['macro_f1']:.4f}")
    print(f"Weighted F1: {result.metrics['weighted_f1']:.4f}")
    
    for k in [2, 3, 4, 5]:
        if result.metrics.get(f"top{k}_accuracy") is not None:
            print(f"Top-{k} Accuracy: {result.metrics[f'top{k}_accuracy']:.4f}")
            print(f"Top-{k} Precision macro: {result.metrics[f'top{k}_precision_macro']:.4f}")
            print(f"Top-{k} Recall macro: {result.metrics[f'top{k}_recall_macro']:.4f}")
            print(f"Top-{k} Macro F1: {result.metrics[f'top{k}_macro_f1']:.4f}")
            print(f"Top-{k} Weighted F1: {result.metrics[f'top{k}_weighted_f1']:.4f}")
        
    print(f"Confusion matrix heatmap: {result.confusion_matrix_path}")
    print(f"Artifacts saved in: {result.output_dir}")


def run_logo_cross_validation(
    csv_path: Union[str, Path],
    selected_characteristics: Optional[Union[str, Sequence[str]]] = None,
    subject_column: Optional[str] = None,
    class_column: Optional[str] = None,
    class_mode: str = "cmv",
    characteristics_column: Optional[str] = None,
    output_dir: Optional[Union[str, Path]] = None,
    chunksize: int = DEFAULT_CHUNKSIZE,
    probability: bool = False,
) -> SVMLogoTrainingResult:
    csv_path = Path(csv_path)
    
    header = pd.read_csv(csv_path, nrows=0)
    resolved_subject_column = _resolve_column_from_candidates(
        header.columns, (subject_column,) if subject_column else SUBJECT_COLUMN_CANDIDATES
    )
    resolved_class_column = _resolve_column_from_candidates(
        header.columns, (class_column,) if class_column else CLASS_COLUMN_CANDIDATES
    )
    resolved_characteristics_column = _resolve_column_from_candidates(
        header.columns,
        (characteristics_column,) if characteristics_column else CHARACTERISTICS_COLUMN_CANDIDATES,
    )
    resolved_class_mode = _normalize_class_mode(class_mode)
    selected_characteristics_norm = _normalize_selector(selected_characteristics)

    _, available_subjects = _scan_metadata(
        csv_path=csv_path,
        subject_column=resolved_subject_column,
        class_column=resolved_class_column,
        class_mode=resolved_class_mode,
        characteristics_column=resolved_characteristics_column,
        selected_characteristics=selected_characteristics_norm,
        chunksize=chunksize,
    )
    
    if len(available_subjects) < 2:
        raise ValueError(f"Se requieren al menos 2 sujetos para LOGO CV. Se encontraron: {len(available_subjects)}")
        
    print(f"=== Iniciando LOGO CV con {len(available_subjects)} sujetos: {available_subjects} ===")
    
    def _run_fold(test_subject):
        print(f"\n--- Evaluando sujeto (Fold): {test_subject} ---")
        return train_svm_from_csv(
            csv_path=csv_path,
            test_csv_path=None,
            train_subject=None,
            test_subject=test_subject,
            selected_characteristics=selected_characteristics_norm,
            subject_column=subject_column,
            class_column=class_column,
            class_mode=class_mode,
            characteristics_column=characteristics_column,
            output_dir=output_dir,
            chunksize=chunksize,
            probability=probability,
        )

    import os
    n_jobs = min(len(available_subjects), os.cpu_count() or 1)
    fold_results = joblib.Parallel(n_jobs=n_jobs, verbose=10)(
        joblib.delayed(_run_fold)(test_subject) for test_subject in available_subjects
    )
        
    summary_records = []
    for res in fold_results:
        rec = {
            "test_subject": res.test_subject,
            "accuracy": res.metrics["accuracy"],
            "precision_macro": res.metrics["precision_macro"],
            "recall_macro": res.metrics["recall_macro"],
            "macro_f1": res.metrics["macro_f1"],
            "weighted_f1": res.metrics["weighted_f1"],
        }
        for k in [2, 3, 4, 5]:
            rec[f"top{k}_accuracy"] = res.metrics.get(f"top{k}_accuracy")
            rec[f"top{k}_precision_macro"] = res.metrics.get(f"top{k}_precision_macro")
            rec[f"top{k}_recall_macro"] = res.metrics.get(f"top{k}_recall_macro")
            rec[f"top{k}_macro_f1"] = res.metrics.get(f"top{k}_macro_f1")
            rec[f"top{k}_weighted_f1"] = res.metrics.get(f"top{k}_weighted_f1")
            
        rec["train_examples"] = res.metrics["train_examples"]
        rec["train_examples_min"] = res.metrics["train_examples_min"]
        rec["train_examples_max"] = res.metrics["train_examples_max"]
        rec["train_examples_std"] = res.metrics["train_examples_std"]
        rec["test_examples"] = res.metrics["test_examples"]
        rec["test_examples_min"] = res.metrics["test_examples_min"]
        rec["test_examples_max"] = res.metrics["test_examples_max"]
        rec["test_examples_std"] = res.metrics["test_examples_std"]
        summary_records.append(rec)
        
    summary_df = pd.DataFrame(summary_records)
    
    mean_record = summary_df.mean(numeric_only=True).to_dict()
    mean_record["test_subject"] = "MEAN"
    summary_df = pd.concat([summary_df, pd.DataFrame([mean_record])], ignore_index=True)
    
    root_output_dir = Path(output_dir) if output_dir is not None else Path(DEFAULT_UI_OUTPUT_DIR)
    
    run_name = f"{csv_path.stem}__LOGO_CV"
    if selected_characteristics_norm is not None:
        characteristics_suffix = "-".join(selected_characteristics_norm)
        run_name = f"{run_name}__char-{characteristics_suffix}"
    run_name = f"{run_name}__class-{resolved_class_mode}"
    
    logo_run_dir = root_output_dir / "svm_frame_training" / run_name
    logo_run_dir.mkdir(parents=True, exist_ok=True)
    
    summary_path = logo_run_dir / "logo_cv_summary.csv"
    summary_df.to_csv(summary_path, index=False)
    
    # Calcular e imprimir matriz de confusion global (suma de todos los folds)
    all_y_true = []
    all_y_pred = []
    for res in fold_results:
        try:
            preds_df = pd.read_csv(res.predictions_path)
            all_y_true.extend(preds_df["y_true"].tolist())
            all_y_pred.extend(preds_df["y_pred"].tolist())
        except Exception as e:
            print(f"Error leyendo predicciones de fold {res.test_subject}: {e}")
            
    if all_y_true and all_y_pred:
        global_labels = sorted({str(label) for label in np.unique(all_y_true + all_y_pred)})
        global_cm = confusion_matrix(all_y_true, all_y_pred, labels=global_labels)
        global_cm_path = logo_run_dir / "logo_cv_confusion_matrix_heatmap.png"
        _save_confusion_matrix_heatmap(global_cm, global_labels, global_cm_path)
        print(f"Global confusion matrix saved in: {global_cm_path}")
    
    print(f"\n=== Resumen LOGO CV ===")
    print(summary_df.to_string(index=False))
    print(f"Resumen guardado en: {summary_path}")
    
    return SVMLogoTrainingResult(
        fold_results=fold_results,
        metrics_summary_path=summary_path,
        summary_df=summary_df
    )


def main() -> int:
    result = run_as_script()
    if result is None:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())