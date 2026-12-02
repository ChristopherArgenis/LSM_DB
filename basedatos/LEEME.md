# Base de datos portátil

`lsm.backup` es la base completa de LSM_DB en un solo archivo (unos 220 KB): las 15 tablas, las 1,006 señas del DLSM CDMX 2017, palabras, glosas, definiciones, la función que valida `datos_fonologicos` y el diseño actual (`definicion_video`, `mano_dominante` en `senante`).

## Cargarla en una computadora (Windows)

1. Ten instalado y encendido **PostgreSQL** (versión 16 o más nueva).
2. Doble clic en `crear_base.bat`.
3. Escribe la contraseña del usuario `postgres` de esa computadora.
4. El script crea la base **`lsm_db`**, carga la copia, revisa que tenga 15 tablas y 1,006 señas, y deja lista la conexión en `Backend\conexion.txt`.

Si `lsm_db` ya existe, pregunta antes de reemplazarla. No toca ninguna otra base.

## Rehacer la copia

`lsm.backup` se generó con los scripts del repositorio (`sql/01_schema.sql`, `sql/02_datos_dlsm_cdmx.sql`, `sql/02b_glosas_dlsm_cdmx.sql`) y:

    pg_dump -Fc -n lsm --no-owner -d lsm_db -f lsm.backup

Diagrama del flujo: `docs/img/flujo_base_datos.png`.
