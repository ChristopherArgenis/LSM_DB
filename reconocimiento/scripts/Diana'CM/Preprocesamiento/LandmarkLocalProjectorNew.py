

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:
    from Utils.DynamicUIInput import UIArgument, DynamicUIInput
    from Utils.LandmarkParsing import LandmarkParsing as _LandmarkParsing
except ImportError:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from Utils.DynamicUIInput import UIArgument, DynamicUIInput
    from Utils.LandmarkParsing import LandmarkParsing as _LandmarkParsing


def _ensure_csv_path(path_value: str, role: str) -> str:
    if path_value is None:
        raise ValueError(f"La ruta de {role} no puede ser None.")
    path_text = str(path_value).strip()
    if not path_text:
        raise ValueError(f"La ruta de {role} no puede estar vacia.")
    if path_text.lower().endswith(".csv"):
        return path_text
    return f"{path_text}.csv"


def _normalize_text_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text).strip().lower())


@dataclass(frozen=True)
class _CoordinateRecord:
    base: str
    keypoint: str
    x: Optional[str]
    y: Optional[str]
    z: Optional[str]
    frame: str
    model: str
    landmark_type: Optional[str] = None


def _interleave_coordinate_columns(pairs: Sequence[_CoordinateRecord]) -> List[str]:
    cols: List[str] = []
    for p in pairs:
        if p.x:
            cols.append(p.x)
        if p.y:
            cols.append(p.y)
        if p.z:
            cols.append(p.z)
    return cols


class LandmarkLocalProjectorNew:
    """Proyecta landmarks de mano hacia una base."""

    _HAND_MODEL_NAMES = {"hands", "left_hand", "right_hand"}

    _HAND_TOKEN_TO_KP_INDEX = {
        ("wrist",): (0,),
        ("index", "mcp"): (5,),
        ("middle", "mcp"): (9,),
        ("pinky", "mcp"): (17,),
    }

    def __init__(
        self,
        output_dtype: str = "float64",
        cache_dir: Optional[str] = None,
        palm_static: bool = False,
        target_landmark_type: str = "all",
    ) -> None:
        self.output_dtype = output_dtype
        self.cache_dir = cache_dir
        self.palm_static = palm_static
        self.target_landmark_type = str(target_landmark_type).strip().lower()
        self._schema_cache_mem: Dict[str, List[_CoordinateRecord]] = {}
        self._default_cache_subdir = "_local_projector_cache"

    def _log_tag(self) -> str:
        return self.__class__.__name__

    def _columns_fingerprint(self, columns: Sequence[str]) -> str:
        h = hashlib.sha256()
        for c in columns:
            h.update(str(c).encode("utf-8", errors="ignore"))
            h.update(b"\x1f")
        return h.hexdigest()

    def _cache_base_for_source(self, source_path: str) -> Path:
        source = Path(source_path)
        path_hash = hashlib.md5(str(source.resolve()).encode("utf-8")).hexdigest()[:8]
        if self.cache_dir:
            cache_root = Path(self.cache_dir)
            cache_root.mkdir(parents=True, exist_ok=True)
            return cache_root / f"{source.stem}_{path_hash}.projcache"
        cache_root = source.parent / self._default_cache_subdir
        cache_root.mkdir(parents=True, exist_ok=True)
        return cache_root / f"{source.stem}_{path_hash}.projcache"

    def _cache_paths(self, source_path: str) -> Tuple[Path, Path]:
        base = self._cache_base_for_source(source_path)
        return base.with_suffix(base.suffix + ".parquet"), base.with_suffix(base.suffix + ".meta.json")

    def _schema_cache_path(self, source_path: str) -> Path:
        base = self._cache_base_for_source(source_path)
        return base.with_suffix(base.suffix + ".schema.json")

    def _file_signature(self, source_path: str) -> Dict[str, object]:
        p = Path(source_path)
        st = p.stat()
        return {
            "path": str(p.resolve()),
            "size": int(st.st_size),
            "mtime_ns": int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
        }

    def _is_signature_equal(self, a: Dict[str, object], b: Dict[str, object]) -> bool:
        return a.get("path") == b.get("path") and a.get("size") == b.get("size") and a.get("mtime_ns") == b.get("mtime_ns")

    def _read_cache_meta(self, meta_path: Path) -> Optional[Dict[str, object]]:
        if not meta_path.exists():
            return None
        try:
            with meta_path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def _write_cache_meta(self, meta_path: Path, signature: Dict[str, object]) -> None:
        with meta_path.open("w", encoding="utf-8") as f:
            json.dump(signature, f, ensure_ascii=False)

    def _read_from_path(self, input_csv: str) -> pd.DataFrame:
        input_csv = _ensure_csv_path(input_csv, "entrada")
        source_path = str(Path(input_csv).resolve())

        cache_parquet, cache_meta = self._cache_paths(source_path)
        src_sig = self._file_signature(source_path)
        cached_sig = self._read_cache_meta(cache_meta)
        if cache_parquet.exists() and cached_sig and self._is_signature_equal(src_sig, cached_sig):
            try:
                df_cache = pd.read_parquet(cache_parquet, engine="pyarrow")
                print(f"{self._log_tag()} cache hit: {cache_parquet.name}")
                return df_cache
            except Exception:
                pass

        df = pd.read_csv(input_csv, engine="c")

        try:
            df.to_parquet(cache_parquet, engine="pyarrow")
            self._write_cache_meta(cache_meta, self._file_signature(source_path))
            print(f"{self._log_tag()} cache generado: {cache_parquet.name}")
        except Exception as e:
            print(f"Aviso: no se pudo generar cache Parquet ({e}).")
        return df

    def _persist_binary_sidecar(self, csv_path: str, df: pd.DataFrame) -> None:
        try:
            cache_parquet, cache_meta = self._cache_paths(csv_path)
            df.to_parquet(cache_parquet, engine="pyarrow")
            self._write_cache_meta(cache_meta, self._file_signature(csv_path))
        except Exception as e:
            print(f"Aviso: no se pudo guardar cache Parquet de salida ({e}).")

    def _prepare_input_dataframe(self, source: Any) -> pd.DataFrame:
        if source is None:
            raise ValueError("Se requiere una entrada: ruta CSV o DataFrame.")
        if isinstance(source, pd.DataFrame):
            return source.copy()
        if isinstance(source, (str, os.PathLike)):
            return self._read_from_path(str(source))
        raise TypeError("Entrada no soportada. Use ruta CSV o pandas.DataFrame.")

    def _context_id(self, frame: str, model: Optional[str] = None, landmark_type: Optional[str] = None) -> str:
        ctx = frame
        if model and model in self._HAND_MODEL_NAMES:
            ctx = f"{ctx}::{model}"
        if landmark_type:
            ctx = f"{ctx}::{landmark_type}"
        return ctx

    def _find_record_index(
        self,
        pair_entries: Sequence[Dict[str, Any]],
        context_id: str,
        model_candidates: Sequence[str],
        required_tokens: Tuple[str, ...],
        candidate_indices: Optional[Sequence[int]] = None,
    ) -> int:
        candidate_set = set(model_candidates)
        search_indices = range(len(pair_entries)) if candidate_indices is None else candidate_indices

        for idx in search_indices:
            entry = pair_entries[idx]
            if entry["context_id"] != context_id:
                continue
            if entry["model"] not in candidate_set:
                continue
            if self._record_matches_tokens(entry["model"], entry["keypoint_norm"], required_tokens):
                return idx

        raise ValueError(
            "No se encontro el landmark requerido en el contexto="
            f"{context_id}, modelos={sorted(candidate_set)}, tokens={required_tokens}."
        )

    def _record_matches_tokens(self, model_key: str, keypoint_norm: str, required_tokens: Tuple[str, ...]) -> bool:
        kp_index = self._extract_kp_index(keypoint_norm)
        if kp_index is None:
            return False
        if model_key in self._HAND_MODEL_NAMES:
            expected_indices = self._HAND_TOKEN_TO_KP_INDEX.get(required_tokens)
            return expected_indices is not None and kp_index in expected_indices
        return False

    @staticmethod
    def _extract_kp_index(keypoint_norm: str) -> Optional[int]:
        match = re.search(r"kp(\d+)", keypoint_norm)
        if match is None:
            return None
        return int(match.group(1))

    def _infer_coordinate_records(self, all_columns: Sequence[str]) -> List[_CoordinateRecord]:
        parsed_columns = _LandmarkParsing.parse_columns_metadata(all_columns, strict=False)
        
        groups: Dict[Tuple[str, Optional[str]], Dict[str, Any]] = {}
        for p in parsed_columns:
            if p.axis not in ("x", "y", "z"):
                continue
            
            key = (p.base, p.landmark_type)
            if key not in groups:
                groups[key] = {
                    "base": p.base,
                    "keypoint": p.normalized_kp,
                    "frame": f"frame_{p.frame_idx}",
                    "model": p.model,
                    "landmark_type": p.landmark_type,
                    "columns": {}
                }
            groups[key]["columns"][p.axis] = p.raw_text
            
        records: List[_CoordinateRecord] = []
        for g in groups.values():
            if g["columns"].get("x") and g["columns"].get("y"):
                records.append(
                    _CoordinateRecord(
                        base=str(g["base"]),
                        keypoint=str(g["keypoint"]),
                        x=g["columns"].get("x"),
                        y=g["columns"].get("y"),
                        z=g["columns"].get("z"),
                        frame=str(g["frame"]),
                        model=str(g["model"]),
                        landmark_type=g.get("landmark_type"),
                    )
                )
        return records

    def _load_pairs_from_schema_cache(self, source_path: Optional[str], columns: Sequence[str]) -> Optional[List[_CoordinateRecord]]:
        if source_path is None:
            return None
        schema_path = self._schema_cache_path(source_path)
        if not schema_path.exists():
            return None
        fp = self._columns_fingerprint(columns)
        mem_key = f"{source_path}::{fp}"
        if mem_key in self._schema_cache_mem:
            return self._schema_cache_mem[mem_key]
        try:
            with schema_path.open("r", encoding="utf-8") as f:
                payload = json.load(f)
            if payload.get("columns_fingerprint") != fp:
                return None
            pairs = [
                _CoordinateRecord(
                    base=p["base"],
                    keypoint=p.get("keypoint", p["base"]),
                    x=p.get("x"),
                    y=p.get("y"),
                    z=p.get("z"),
                    frame=p["frame"],
                    model=p["model"],
                    landmark_type=p.get("landmark_type"),
                )
                for p in payload.get("pairs", [])
            ]
            if not pairs:
                return None
            self._schema_cache_mem[mem_key] = pairs
            print(f"{self._log_tag()} schema cache hit: {schema_path.name}")
            return pairs
        except Exception:
            return None

    def _save_pairs_to_schema_cache(self, source_path: Optional[str], columns: Sequence[str], pairs: Sequence[_CoordinateRecord]) -> None:
        if source_path is None:
            return
        try:
            schema_path = self._schema_cache_path(source_path)
            payload = {
                "columns_fingerprint": self._columns_fingerprint(columns),
                "pairs": [
                    {
                        "base": p.base,
                        "keypoint": p.keypoint,
                        "x": p.x,
                        "y": p.y,
                        "z": p.z,
                        "frame": p.frame,
                        "model": p.model,
                        "landmark_type": p.landmark_type,
                    }
                    for p in pairs
                ],
            }
            with schema_path.open("w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
        except Exception as e:
            print(f"Aviso: no se pudo guardar schema cache ({e}).")

    def _infer_pairs_cached(self, all_columns: Sequence[str], source_path: Optional[str]) -> List[_CoordinateRecord]:
        cached = self._load_pairs_from_schema_cache(source_path, all_columns)
        if cached is not None:
            return cached

        pairs = self._infer_coordinate_records(all_columns)
        if not pairs:
            raise ValueError(
                "No se pudieron inferir pares de coordenadas con al menos dos ejes válidos "
                "a partir de las columnas proporcionadas."
            )
        self._save_pairs_to_schema_cache(source_path, all_columns, pairs)
        mem_key = f"{source_path if source_path is not None else '__memory__'}::{self._columns_fingerprint(all_columns)}"
        self._schema_cache_mem[mem_key] = pairs
        return pairs

    def _resolve_output_dtype(self) -> np.dtype:
        key = str(self.output_dtype).strip().lower()
        if key in {"float64", "fp64", "double"}:
            return np.float64
        if key in {"float32", "fp32", "single"}:
            return np.float32
        raise ValueError("output_dtype debe ser 'float64' o 'float32'.")

    def _write_csv_chunked(
        self,
        base_df: pd.DataFrame,
        interleaved: Sequence[str],
        normalized_values: np.ndarray,
        output_csv: str,
        chunk_rows: int = 2048,
    ) -> None:
        first = True
        cols = list(interleaved)
        for start in range(0, len(base_df), chunk_rows):
            end = min(len(base_df), start + chunk_rows)
            chunk = base_df.iloc[start:end].copy()
            chunk.loc[:, cols] = normalized_values[start:end]
            chunk.to_csv(output_csv, mode="w" if first else "a", index=False, header=first)
            first = False

    def _validate_n_jobs(self, n_jobs: int) -> int:
        if n_jobs == -1:
            return -1
        if int(n_jobs) < 1:
            raise ValueError("n_jobs debe ser -1 o un entero >= 1.")
        return int(n_jobs)

    def _split_row_ranges(self, n_rows: int, n_jobs: int) -> List[Tuple[int, int]]:
        if n_rows == 0:
            return []
        workers = (os.cpu_count() or 1) if n_jobs == -1 else max(1, int(n_jobs))
        workers = min(workers, n_rows)
        chunk = int(math.ceil(n_rows / workers))
        ranges: List[Tuple[int, int]] = []
        start = 0
        while start < n_rows:
            end = min(n_rows, start + chunk)
            ranges.append((start, end))
            start = end
        return ranges

    def _apply_projection_chunk(
        self,
        values_chunk: np.ndarray,
        pairs: Sequence[_CoordinateRecord],
        interleaved: Sequence[str],
        skip_missing_hand: bool,
    ) -> np.ndarray:
        
        col_to_idx = {column: idx for idx, column in enumerate(interleaved)}
        pair_entries: List[Dict[str, Any]] = []
        for pair in pairs:
            kp_idx = self._extract_kp_index(_normalize_text_token(pair.keypoint))
            pair_entries.append(
                {
                    "frame": pair.frame,
                    "model": pair.model,
                    "landmark_type": pair.landmark_type,
                    "context_id": self._context_id(pair.frame, pair.model, pair.landmark_type),
                    "keypoint_norm": _normalize_text_token(pair.keypoint),
                    "kp_idx": kp_idx,
                    "x_idx": col_to_idx[pair.x] if pair.x else None,
                    "y_idx": col_to_idx[pair.y] if pair.y else None,
                    "z_idx": col_to_idx[pair.z] if pair.z else None,
                }
            )

        target_mask = np.array([entry["model"] in self._HAND_MODEL_NAMES for entry in pair_entries], dtype=bool)
        if not np.any(target_mask):
            raise ValueError("El proyector no encontro modelos de mano (hands/left_hand/right_hand) en las columnas con coordenadas válidas (X, Y).")

        if np.isinf(values_chunk).any():
            raise ValueError("El proyector no admite infinitos en las coordenadas aportadas.")

        out = values_chunk.copy()
        context_model_all: Dict[str, Dict[str, List[int]]] = {}
        for idx, entry in enumerate(pair_entries):
            context_id = entry["context_id"]
            model_key = entry["model"]
            context_model_all.setdefault(context_id, {}).setdefault(model_key, []).append(idx)

        unique_contexts = sorted(context_model_all.keys())
        epsilon = sys.float_info.epsilon

        for context_id in unique_contexts:
            hand_candidate_indices: List[int] = []
            for candidate_model in self._HAND_MODEL_NAMES:
                hand_candidate_indices.extend(context_model_all[context_id].get(candidate_model, []))

            if not hand_candidate_indices:
                if skip_missing_hand:
                    continue
                raise ValueError(f"No se encontro mano en el contexto {context_id}, necesario para proyectar.")

            kp_entries = {}
            for idx in hand_candidate_indices:
                entry = pair_entries[idx]
                if entry["kp_idx"] is not None:
                    kp_entries[entry["kp_idx"]] = entry
                    
            if 0 not in kp_entries or 5 not in kp_entries or 9 not in kp_entries or 17 not in kp_entries:
                if skip_missing_hand:
                    continue
                raise ValueError(f"No se encontraron landmarks base (0, 5, 9, 17) en el contexto {context_id}.")
                
            wrist_entry = kp_entries[0]
            index_entry = kp_entries[5]
            middle_entry = kp_entries[9]
            pinky_entry = kp_entries[17]

            axis_valid = (
                np.isfinite(out[:, wrist_entry["x_idx"]]) & np.isfinite(out[:, wrist_entry["y_idx"]]) &
                np.isfinite(out[:, index_entry["x_idx"]]) & np.isfinite(out[:, index_entry["y_idx"]]) &
                np.isfinite(out[:, middle_entry["x_idx"]]) & np.isfinite(out[:, middle_entry["y_idx"]]) &
                np.isfinite(out[:, pinky_entry["x_idx"]]) & np.isfinite(out[:, pinky_entry["y_idx"]])
            )
            
            row_indices = np.flatnonzero(axis_valid)
            if row_indices.size == 0:
                continue

            n_rows = len(row_indices)
            
            points = np.zeros((n_rows, 21, 3))
            
            # Invertir X para la mano izquierda convierte su quiralidad a una mano derecha
            is_left = ("left_hand" in context_id)
            
            for i in range(21):
                if i in kp_entries:
                    entry = kp_entries[i]
                    x_col = entry["x_idx"]
                    y_col = entry["y_idx"]
                    z_col = entry["z_idx"]
                    
                    if x_col is not None:
                        xs = out[row_indices, x_col]
                        points[:, i, 0] = -xs if is_left else xs
                        # points[:, i, 0] = xs
                    if y_col is not None:
                        points[:, i, 1] = out[row_indices, y_col]
                    if z_col is not None:
                        points[:, i, 2] = out[row_indices, z_col]
                        
            wrist = points[:, 0, :]
            index_mcp = points[:, 5, :]
            middle_mcp = points[:, 9, :]
            pinky_mcp = points[:, 17, :]
            
            # 1. Vector de la palma (Eje Y)
            v_middle = middle_mcp - wrist
            v_middle_norm = np.linalg.norm(v_middle, axis=1, keepdims=True) + epsilon
            palm_axis = v_middle / v_middle_norm

            # 2. Vector transversal ortogonalizado (Eje X)
            v_transversal = pinky_mcp - index_mcp
            v_transversal_ortogonal = v_transversal - np.sum(v_transversal * palm_axis, axis=1, keepdims=True) * palm_axis
            v_transversal_norm = np.linalg.norm(v_transversal_ortogonal, axis=1, keepdims=True) + epsilon
            transversal_axis = v_transversal_ortogonal / v_transversal_norm

            # 3. Vector normal (Eje Z = X cross Y)
            palm_normal_unnorm = np.cross(transversal_axis, palm_axis)
            palm_normal_norm = np.linalg.norm(palm_normal_unnorm, axis=1, keepdims=True) + epsilon
            palm_normal = palm_normal_unnorm / palm_normal_norm
            
            P_trans = points - wrist[:, np.newaxis, :]
            
            # 4. Matriz de rotación en orden [X, Y, Z] y proyección espacial
            rotated_points = np.zeros((n_rows, 21, 3))
            rotated_points[:, :, 0] = np.sum(P_trans * transversal_axis[:, np.newaxis, :], axis=2)
            rotated_points[:, :, 1] = np.sum(P_trans * palm_axis[:, np.newaxis, :], axis=2)
            rotated_points[:, :, 2] = np.sum(P_trans * palm_normal[:, np.newaxis, :], axis=2)
            
            scale_factor = 1.0 / v_middle_norm
            rotated_scaled = rotated_points * scale_factor[:, np.newaxis]
            
            if self.palm_static:
                reconstructed = np.zeros((n_rows, 21, 3))
                reconstructed[:, 0] = [0.0, 0.0, 0.0]
                reconstructed[:, 5] = [-0.35, 0.95, 0.0]
                reconstructed[:, 9] = [0.0, 1.0, 0.0]
                reconstructed[:, 13] = [0.35, 0.95, 0.0]
                reconstructed[:, 17] = [0.65, 0.85, 0.0]
                
                fingers = {
                    'thumb': [0, 1, 2, 3, 4],
                    'index': [5, 6, 7, 8],
                    'middle': [9, 10, 11, 12],
                    'ring': [13, 14, 15, 16],
                    'pinky': [17, 18, 19, 20]
                }
                
                for key in fingers:
                    indices = fingers[key]
                    for i in range(len(indices) - 1):
                        start_idx = indices[i]
                        end_idx = indices[i + 1]
                        
                        bone_offset = rotated_scaled[:, end_idx, :] - rotated_scaled[:, start_idx, :]
                        reconstructed[:, end_idx, :] = reconstructed[:, start_idx, :] + bone_offset
                final_points = reconstructed
            else:
                final_points = rotated_scaled

            for i in range(21):
                if i in kp_entries:
                    entry = kp_entries[i]
                    x_col = entry["x_idx"]
                    y_col = entry["y_idx"]
                    z_col = entry["z_idx"]
                    
                    if x_col is not None:
                        out[row_indices, x_col] = final_points[:, i, 0]
                    if y_col is not None:
                        out[row_indices, y_col] = final_points[:, i, 1]
                    if z_col is not None:
                        out[row_indices, z_col] = final_points[:, i, 2]

        return out

    def _process_values(
        self,
        values: np.ndarray,
        pairs: Sequence[_CoordinateRecord],
        interleaved: Sequence[str],
        n_jobs: int,
        skip_missing_hand: bool,
    ) -> np.ndarray:
        n_rows = values.shape[0]
        if n_rows == 0:
            return np.empty((0, values.shape[1]), dtype=np.float64)

        ranges = self._split_row_ranges(n_rows, n_jobs)
        if n_jobs == 1 or len(ranges) == 1:
            return self._apply_projection_chunk(values, pairs, interleaved, skip_missing_hand)

        projected = np.empty((n_rows, values.shape[1]), dtype=np.float64)
        try:
            from joblib import Parallel, delayed

            chunks = Parallel(n_jobs=n_jobs, backend="threading")(
                delayed(self._apply_projection_chunk)(
                    values[s:e],
                    pairs,
                    interleaved,
                    skip_missing_hand,
                )
                for s, e in ranges
            )
            for (s, e), chunk in zip(ranges, chunks):
                projected[s:e] = chunk
            return projected
        except ImportError:
            import concurrent.futures

            workers = (os.cpu_count() or 1) if n_jobs == -1 else max(1, int(n_jobs))
            workers = min(workers, len(ranges))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(
                        self._apply_projection_chunk,
                        values[s:e],
                        pairs,
                        interleaved,
                        skip_missing_hand,
                    ): (s, e)
                    for (s, e) in ranges
                }
                for future in concurrent.futures.as_completed(futures):
                    s, e = futures[future]
                    projected[s:e] = future.result()
            return projected

    def apply_projection(
        self,
        source: Any,
        n_jobs: int = 1,
        output_csv: Optional[str] = None,
        return_df: bool = True,
        csv_write_chunk_rows: int = 2048,
        output_dtype: str = "float64",
        cache_dir: Optional[str] = None,
        skip_missing_hand: bool = True,
    ) -> Optional[pd.DataFrame]:
        n_jobs = self._validate_n_jobs(n_jobs)
        source_path = str(source) if isinstance(source, (str, os.PathLike)) else None

        df = self._prepare_input_dataframe(source=source)
        pairs = self._infer_pairs_cached(df.columns, source_path=source_path)

        if self.target_landmark_type != "all":
            filtered_pairs = []
            for p in pairs:
                p_type = p.landmark_type or "unknown"
                if p_type == self.target_landmark_type:
                    filtered_pairs.append(p)
            pairs = filtered_pairs
            if not pairs:
                print(f"Advertencia: No se encontraron landmarks del tipo '{self.target_landmark_type}'. No se aplicará proyección.")
                return df if return_df else None

        interleaved = _interleave_coordinate_columns(pairs)
        values = df.loc[:, interleaved].to_numpy(dtype=np.float64, copy=False)

        print(
            f"Iniciando proyección a base local con {self._log_tag()} ("
            f"grouping=frame+model+landmark_type, target_type={self.target_landmark_type}, n_jobs={n_jobs}"
            ")"
        )

        projected_interleaved = self._process_values(
            values=values,
            pairs=pairs,
            interleaved=interleaved,
            n_jobs=n_jobs,
            skip_missing_hand=skip_missing_hand,
        )

        target_dtype = np.float32 if str(output_dtype).strip().lower() in {"float32", "fp32", "single"} else np.float64
        if target_dtype != np.float64:
            projected_interleaved = projected_interleaved.astype(target_dtype, copy=False)

        df_out: Optional[pd.DataFrame] = None
        if return_df:
            df_out = df.copy()
            df_out.loc[:, interleaved] = projected_interleaved

        resolved_output = output_csv
        if resolved_output is not None:
            resolved_output = _ensure_csv_path(str(resolved_output), "salida")
            self._write_csv_chunked(
                base_df=df,
                interleaved=interleaved,
                normalized_values=projected_interleaved,
                output_csv=resolved_output,
                chunk_rows=max(1, int(csv_write_chunk_rows)),
            )
            if df_out is not None:
                self._persist_binary_sidecar(resolved_output, df_out)
            print(f"Procesamiento finalizado. Archivo guardado en: {resolved_output}")

        if return_df:
            if df_out is None:
                df_out = df.copy()
                df_out.loc[:, interleaved] = projected_interleaved
            return df_out
        return None


def apply_local_projection(
    source: Any,
    n_jobs: int = 1,
    output_csv: Optional[str] = None,
    return_df: bool = True,
    csv_write_chunk_rows: int = 2048,
    output_dtype: str = "float64",
    cache_dir: Optional[str] = None,
    skip_missing_hand: bool = True,
    palm_static: bool = False,
    target_landmark_type: str = "all",
) -> Optional[pd.DataFrame]:
    projector = LandmarkLocalProjectorNew(
        output_dtype=output_dtype,
        cache_dir=cache_dir,
        palm_static=palm_static,
        target_landmark_type=target_landmark_type,
    )
    return projector.apply_projection(
        source=source,
        n_jobs=n_jobs,
        output_csv=output_csv,
        return_df=return_df,
        csv_write_chunk_rows=csv_write_chunk_rows,
        skip_missing_hand=skip_missing_hand,
    )


def run_as_script() -> None:
    ui_args = [
        UIArgument("n_jobs", "Número de jobs (-1 o >=1)", int, 1),
        UIArgument("output_csv", "Salida CSV (opcional)", str, ""),
        UIArgument("return_df", "Retornar DataFrame", bool, False),
        UIArgument("csv_write_chunk_rows", "Filas por chunk al escribir", int, 2048),
        UIArgument("palm_static", "Reconstruir palma rígida", bool, False),
        UIArgument("target_landmark_type", "Tipo de landmark (all, world, normalized)", str, "all"),
    ]

    selected, params = DynamicUIInput.request_input(
        file_title="Seleccione CSV de entrada para LandmarkLocalProjectorNew",
        filetypes=[("CSV", "*.csv")],
        arguments=ui_args,
        multiple_files=False,
    )

    if not selected:
        print("Operación cancelada: no se seleccionó archivo de entrada.")
        return
    if params is None:
        print("Operación cancelada: no se confirmaron parámetros.")
        return

    input_csv = _ensure_csv_path(str(selected), "entrada")
    output_csv_raw = str(params.get("output_csv", "")).strip()
    output_csv = output_csv_raw if output_csv_raw else f"{Path(input_csv).with_suffix('').as_posix()}_projected.csv"

    apply_local_projection(
        source=input_csv,
        n_jobs=int(params.get("n_jobs", 1)),
        output_csv=output_csv,
        return_df=bool(params.get("return_df", False)),
        csv_write_chunk_rows=int(params.get("csv_write_chunk_rows", 2048)),
        palm_static=bool(params.get("palm_static", False)),
        target_landmark_type=str(params.get("target_landmark_type", "all")),
    )


if __name__ == "__main__":
    run_as_script()
