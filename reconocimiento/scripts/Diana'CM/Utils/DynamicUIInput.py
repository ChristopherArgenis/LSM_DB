"""
===============================================================================
MANUAL DE USO DE LA BIBLIOTECA - DynamicUIInput
===============================================================================
Este módulo proporciona una interfaz estandarizada para solicitar archivos y 
parámetros de configuración al usuario. Está diseñado para ser consumido por 
otras aplicaciones o scripts. Utiliza tkinter como motor principal, con 
mecanismos de respaldo nativos en Windows (ctypes) y entrada por consola.

Método principal:
DynamicUIInput.request_input(file_title, filetypes, arguments=None, multiple_files=False, 
                             auto_use_defaults=False, offer_defaults_bypass=True)

Parámetros:
- file_title (str): Título que aparecerá en la ventana de selección de archivos.
- filetypes (List[Tuple[str, str]]): Lista de formatos permitidos. 
  Ejemplo: [("Archivos CSV", "*.csv"), ("Todos", "*.*")]
- arguments (Optional[List[UIArgument]]): Lista de objetos UIArgument que 
  definen los parámetros adicionales a solicitar al usuario. Opcional.
- multiple_files (bool): Si es True, permite seleccionar múltiples archivos y 
  retorna una lista de rutas. Si es False, retorna una única ruta (str).
- auto_use_defaults (bool): Si es True, omite por completo el formulario de 
  parámetros y retorna los valores por defecto definidos en 'arguments'.
- offer_defaults_bypass (bool): Si es True (y auto_use_defaults es False), 
  pregunta al usuario mediante un cuadro de diálogo si desea omitir el 
  formulario y usar los valores por defecto de forma directa.

Retorno:
- Tuple[Union[str, List[str], None], Optional[Dict[str, Any]]]
  Retorna una tupla con (rutas_de_archivos, diccionario_de_parametros).
  Si el usuario cancela la operación de archivo, retorna (None, None).
  Si cancela en la configuración de parámetros, retorna (rutas, None).

Definición de Argumentos (UIArgument):
Para definir los parámetros a solicitar, se debe instanciar la clase UIArgument:
UIArgument(
    name="clave_interna",  # (str) Clave que se usará en el diccionario resultante
    label="Texto a mostrar", # (str) Etiqueta visible en el formulario
    type_caster=tipo_dato,   # (Type) Conversor de tipo (int, float, str, bool)
    default=valor_defecto    # (Any) Valor predeterminado
)

Ejemplos de implementación:

1. Solicitar solo un archivo (sin parámetros):
   ruta, _ = DynamicUIInput.request_input(
       file_title="Seleccione entrada", 
       filetypes=[("CSV", "*.csv")]
   )

2. Solicitar múltiples archivos con parámetros y opción de omitir formulario:
   argumentos = [
       UIArgument(name="iteraciones", label="Iteraciones:", type_caster=int, default=100),
       UIArgument(name="verbose", label="¿Modo detallado?", type_caster=bool, default=True)
   ]
   rutas, parametros = DynamicUIInput.request_input(
       file_title="Seleccione datos",
       filetypes=[("Texto", "*.txt")],
       arguments=argumentos,
       multiple_files=True,
       offer_defaults_bypass=True
   )
===============================================================================
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Type, Union

__all__ = ["UIArgument", "DynamicUIInput", "request_ui_arguments", "request_ui_input"]


@dataclass
class UIArgument:
    """
    Define un argumento que la interfaz debe solicitar al usuario.
    
    Atributos:
        name: Identificador interno del argumento.
        label: Texto a mostrar en la interfaz.
        type_caster: Tipo de dato esperado (str, int, float, bool).
        default: Valor por defecto.
    """
    name: str
    label: str
    type_caster: Type
    default: Any


class DynamicUIInput:
    """
    Clase principal para solicitar archivos y parámetros al usuario.
    Encapsula la lógica de Tkinter, consola y llamadas nativas.
    """

    @classmethod
    def _build_ctypes_filter(cls, filetypes: List[Tuple[str, str]]) -> str:
        """Convierte la lista de filtros de tkinter al formato requerido por ctypes."""
        parts = []
        for desc, ext in filetypes:
            parts.append(f"{desc} ({ext})\0{ext}")
        return "\0".join(parts) + "\0\0"

    @classmethod
    def _pick_file_windows_ctypes(cls, title: str, filetypes: List[Tuple[str, str]], multiple_files: bool = False) -> Union[str, List[str], None]:
        """Fallback nativo de Windows para selección de archivos."""
        if os.name != "nt":
            return None
        
        import ctypes
        from ctypes import wintypes

        class _OPENFILENAMEW(ctypes.Structure):
            """Estructura interna nativa de Windows para el diálogo de archivos."""
            _fields_ = [
                ("lStructSize", wintypes.DWORD),
                ("hwndOwner", wintypes.HWND),
                ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR),
                ("lpstrCustomFilter", wintypes.LPWSTR),
                ("nMaxCustFilter", wintypes.DWORD),
                ("nFilterIndex", wintypes.DWORD),
                ("lpstrFile", wintypes.LPWSTR),
                ("nMaxFile", wintypes.DWORD),
                ("lpstrFileTitle", wintypes.LPWSTR),
                ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR),
                ("lpstrTitle", wintypes.LPCWSTR),
                ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD),
                ("nFileExtension", wintypes.WORD),
                ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM),
                ("lpfnHook", wintypes.LPVOID),
                ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", wintypes.LPVOID),
                ("dwReserved", wintypes.DWORD),
                ("FlagsEx", wintypes.DWORD),
            ]

        buffer_size = 65536
        file_buffer = ctypes.create_unicode_buffer(buffer_size)
        filter_text = cls._build_ctypes_filter(filetypes)

        dialog = _OPENFILENAMEW()
        dialog.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
        dialog.lpstrFilter = filter_text
        dialog.lpstrFile = ctypes.cast(file_buffer, wintypes.LPWSTR)
        dialog.nMaxFile = buffer_size
        dialog.lpstrTitle = title
        
        flags = 0x00000008 | 0x00001000 | 0x00080000  # OFN_NOCHANGEDIR | OFN_FILEMUSTEXIST | OFN_EXPLORER
        if multiple_files:
            flags |= 0x00000200  # OFN_ALLOWMULTISELECT
        dialog.Flags = flags

        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(dialog))
        if ok:
            raw_data = file_buffer.raw.decode('utf-16-le')
            end_pos = raw_data.find('\0\0')
            if end_pos != -1:
                raw_data = raw_data[:end_pos]
                
            parts = raw_data.split('\0')
            if not parts or not parts[0]:
                return None
                
            if len(parts) == 1:
                result = parts[0]
                return [result] if multiple_files else result
            else:
                directory = parts[0]
                filenames = parts[1:]
                results = [os.path.join(directory, f) for f in filenames]
                return results if multiple_files else results[0]
        return None

    @classmethod
    def _pick_file_tkinter(cls, title: str, filetypes: List[Tuple[str, str]], multiple_files: bool = False) -> Union[str, List[str], None]:
        """Selección de archivos utilizando tkinter."""
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            
            if multiple_files:
                file_paths = filedialog.askopenfilenames(
                    title=title,
                    filetypes=filetypes,
                )
                root.destroy()
                return list(file_paths) if file_paths else None
            else:
                file_path = filedialog.askopenfilename(
                    title=title,
                    filetypes=filetypes,
                )
                root.destroy()
                return file_path or None
        except Exception:
            return None

    @classmethod
    def _ask_defaults_bypass_tkinter(cls, title: str) -> Optional[bool]:
        """Pregunta al usuario si desea utilizar los valores por defecto omitiendo el formulario en UI."""
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            result = messagebox.askyesno(
                title,
                "¿Desea utilizar la configuración por defecto y omitir la personalización de parámetros?"
            )
            root.destroy()
            return result
        except ImportError:
            return None

    @classmethod
    def _ask_defaults_bypass_console(cls) -> bool:
        """Fallback de consola para consultar sobre el bypass de configuración."""
        print("\nSe requieren parámetros adicionales de configuración.")
        raw = input("¿Desea utilizar los valores por defecto y omitir la configuración manual? (S/N) [defecto: S]: ").strip().lower()
        if not raw or raw in ('s', 'si', 'y', 'yes', '1'):
            return True
        return False

    @classmethod
    def _ask_args_console(cls, arguments: List[UIArgument]) -> Dict[str, Any]:
        """Fallback de consola para solicitud de parámetros."""
        result = {}
        print("\nPor favor, ingrese los siguientes parámetros:")
        for arg in arguments:
            if arg.type_caster == bool:
                prompt = f"{arg.label} (S/N) [defecto: {'S' if arg.default else 'N'}]: "
                raw = input(prompt).strip().lower()
                if raw in ('s', 'si', 'y', 'yes', '1'):
                    result[arg.name] = True
                elif raw in ('n', 'no', '0'):
                    result[arg.name] = False
                else:
                    result[arg.name] = arg.default
            else:
                prompt = f"{arg.label} [defecto: {arg.default}]: "
                raw = input(prompt).strip()
                if not raw:
                    result[arg.name] = arg.default
                else:
                    try:
                        result[arg.name] = arg.type_caster(raw)
                    except ValueError:
                        print(f"Entrada inválida. Usando valor por defecto: {arg.default}")
                        result[arg.name] = arg.default
        return result

    @classmethod
    def _ask_args_tkinter(cls, title: str, arguments: List[UIArgument]) -> Optional[Dict[str, Any]]:
        """Genera un formulario dinámico en tkinter para recolectar parámetros."""
        try:
            import tkinter as tk
            from tkinter import messagebox
        except ImportError:
            return None

        root = tk.Tk()
        root.title(title)
        root.attributes("-topmost", True)

        window_width = 720
        requested_height = 120 + (len(arguments) * 40)
        screen_width = root.winfo_screenwidth()
        screen_height = root.winfo_screenheight()
        max_height = max(420, screen_height - 120)
        window_height = min(requested_height, max_height)
        x_cordinate = int((screen_width/2) - (window_width/2))
        y_cordinate = int((screen_height/2) - (window_height/2))
        root.geometry(f"{window_width}x{window_height}+{x_cordinate}+{y_cordinate}")
        root.resizable(True, True)
        root.minsize(640, 420)

        input_vars = {}
        result_data: Dict[str, Any] = {}
        form_submitted = False

        main_frame = tk.Frame(root)
        main_frame.pack(fill=tk.BOTH, expand=True)

        scroll_container = tk.Frame(main_frame)
        scroll_container.pack(fill=tk.BOTH, expand=True, padx=20, pady=(20, 10))

        canvas = tk.Canvas(scroll_container, highlightthickness=0)
        scrollbar = tk.Scrollbar(scroll_container, orient=tk.VERTICAL, command=canvas.yview)
        form_frame = tk.Frame(canvas)

        form_window = canvas.create_window((0, 0), window=form_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        def _sync_scroll_region(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _sync_form_width(event):
            canvas.itemconfig(form_window, width=event.width)

        form_frame.bind("<Configure>", _sync_scroll_region)
        canvas.bind("<Configure>", _sync_form_width)

        def _on_mousewheel(event):
            if event.delta:
                canvas.yview_scroll(int(-event.delta / 120), "units")

        root.bind("<MouseWheel>", _on_mousewheel)

        form_frame.columnconfigure(0, weight=1)
        form_frame.columnconfigure(1, weight=1)

        for i, arg in enumerate(arguments):
            tk.Label(form_frame, text=arg.label, anchor="w").grid(row=i, column=0, sticky="w", pady=5, padx=5)
            
            if arg.type_caster == bool:
                var = tk.BooleanVar(value=bool(arg.default))
                chk = tk.Checkbutton(form_frame, variable=var)
                chk.grid(row=i, column=1, sticky="w", pady=5, padx=5)
                input_vars[arg.name] = (var, arg)
            else:
                var = tk.StringVar(value=str(arg.default))
                ent = tk.Entry(form_frame, textvariable=var, width=30)
                ent.grid(row=i, column=1, sticky="ew", pady=5, padx=5)
                input_vars[arg.name] = (var, arg)
                
        def on_submit():
            nonlocal form_submitted
            for name, (var, arg_def) in input_vars.items():
                try:
                    if arg_def.type_caster == bool:
                        result_data[name] = var.get()
                    else:
                        result_data[name] = arg_def.type_caster(var.get())
                except ValueError:
                    messagebox.showerror(
                        "Error de validación", 
                        f"El valor para '{arg_def.label}' debe ser del tipo {arg_def.type_caster.__name__}."
                    )
                    return
            form_submitted = True
            root.destroy()

        def on_cancel():
            root.destroy()

        btn_frame = tk.Frame(main_frame, pady=10)
        btn_frame.pack(side=tk.BOTTOM)
        tk.Button(btn_frame, text="Aceptar", command=on_submit, width=15).pack(side=tk.LEFT, padx=10)
        tk.Button(btn_frame, text="Cancelar", command=on_cancel, width=15).pack(side=tk.RIGHT, padx=10)

        root.protocol("WM_DELETE_WINDOW", on_cancel)
        root.mainloop()

        if form_submitted:
            return result_data
        return None

    # ==========================================
    # MÉTODOS PÚBLICOS DE LA BIBLIOTECA
    # ==========================================

    @classmethod
    def ask_for_file(cls, title: str, filetypes: List[Tuple[str, str]], multiple_files: bool = False) -> Union[str, List[str], None]:
        """
        Solicita un archivo al usuario utilizando tkinter o un fallback nativo.
        """
        result = cls._pick_file_tkinter(title, filetypes, multiple_files)
        if not result:
            result = cls._pick_file_windows_ctypes(title, filetypes, multiple_files)
        return result

    @classmethod
    def request_input(
        cls,
        file_title: str, 
        filetypes: List[Tuple[str, str]], 
        arguments: Optional[List[UIArgument]] = None,
        multiple_files: bool = False,
        auto_use_defaults: bool = False,
        offer_defaults_bypass: bool = True
    ) -> Tuple[Union[str, List[str], None], Optional[Dict[str, Any]]]:
        """
        Maneja el flujo completo de selección de archivos e ingreso de parámetros.
        """
        selected_result = cls.ask_for_file(file_title, filetypes, multiple_files)
        if not selected_result:
            return None, None
            
        captured_args = {}
        if arguments:
            default_args = {arg.name: arg.default for arg in arguments}
            
            # Omisión forzada por la aplicación
            if auto_use_defaults:
                return selected_result, default_args
                
            # Opción para el usuario de omitir el formulario
            if offer_defaults_bypass:
                bypass = cls._ask_defaults_bypass_tkinter("Configuración rápida")
                if bypass is None:
                    bypass = cls._ask_defaults_bypass_console()
                    
                if bypass:
                    return selected_result, default_args

            # Formulario completo
            captured_args = cls._ask_args_tkinter("Configuración de Parámetros", arguments)
            if captured_args is None:
                try:
                    import tkinter as tk  # noqa: F401
                    return selected_result, None 
                except ImportError:
                    captured_args = cls._ask_args_console(arguments)

        return selected_result, captured_args

    @classmethod
    def request_arguments(
        cls,
        title: str,
        arguments: Optional[List[UIArgument]] = None,
        auto_use_defaults: bool = False,
        offer_defaults_bypass: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Solicita solo argumentos al usuario, sin dialogo de seleccion de archivos."""
        if not arguments:
            return {}

        default_args = {arg.name: arg.default for arg in arguments}
        if auto_use_defaults:
            return default_args

        if offer_defaults_bypass:
            bypass = cls._ask_defaults_bypass_tkinter("Configuración rápida")
            if bypass is None:
                bypass = cls._ask_defaults_bypass_console()
            if bypass:
                return default_args

        captured_args = cls._ask_args_tkinter(title, arguments)
        if captured_args is not None:
            return captured_args

        try:
            import tkinter as tk  # noqa: F401
            return None
        except ImportError:
            return cls._ask_args_console(arguments)

# Alias de función para compatibilidad con módulos que lo consumen.
request_ui_input = DynamicUIInput.request_input
request_ui_arguments = DynamicUIInput.request_arguments

# =====================================================================
# Ejemplo de uso (ejecución directa del módulo)
# =====================================================================
if __name__ == "__main__":
    formatos_permitidos = [
        ("Archivos CSV", "*.csv"),
        ("Todos los archivos", "*.*")
    ]
    
    argumentos_requeridos = [
        UIArgument(name="target_n", label="Frames objetivo (n):", type_caster=int, default=15),
        UIArgument(name="videos", label="Nuevos ejemplos por video:", type_caster=int, default=50),
        UIArgument(name="frame_no_reuse", label="¿Sin reutilización global?", type_caster=bool, default=False)
    ]
    
    archivos_rutas, parametros = DynamicUIInput.request_input(
        file_title="Seleccione el archivo",
        filetypes=formatos_permitidos,
        arguments=argumentos_requeridos,
        multiple_files=False,
        auto_use_defaults=False,
        offer_defaults_bypass=True
    )
    
    if archivos_rutas and parametros is not None:
        print("\n--- Ejecución Exitosa ---")
        print(f"Archivo seleccionado: {archivos_rutas}")
        print("\nParámetros capturados:")
        for clave, valor in parametros.items():
            print(f"  {clave}: {valor} ({type(valor).__name__})")
    else:
        print("\nOperación cancelada por el usuario o parámetros incompletos.")