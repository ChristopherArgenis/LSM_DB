@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title Crear la base LSM_DB
echo.
echo  ===============================================
echo   LSM_DB - Crear la base de datos desde lsm.backup
echo  ===============================================
echo.

rem 1. Buscar PostgreSQL (la version mas nueva instalada)
set "PGBIN="
for /d %%D in ("C:\Program Files\PostgreSQL\*") do if exist "%%~D\bin\pg_restore.exe" set "PGBIN=%%~D\bin"
if defined PGBIN (
  set "PSQL=%PGBIN%\psql.exe"
  set "PGRESTORE=%PGBIN%\pg_restore.exe"
) else (
  where pg_restore >nul 2>nul || goto sinpostgres
  set "PSQL=psql"
  set "PGRESTORE=pg_restore"
)
echo  PostgreSQL encontrado: %PGBIN%

rem 2. Pedir la contraseña del usuario postgres (no se ve al escribirla)
set "PGHOST=localhost"
set "PGPORT=5432"
set "PGUSER=postgres"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$p = Read-Host ' Contraseña del usuario postgres' -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p))"`) do set "PGPASSWORD=%%P"

"%PSQL%" -d postgres -Atc "select 1" >nul 2>nul || goto sinconexion
echo  Conexion con PostgreSQL: correcta
echo.

rem 3. Si la base ya existe, preguntar antes de reemplazarla
set "EXISTE="
for /f "usebackq delims=" %%E in (`call "%PSQL%" -d postgres -Atc "select 1 from pg_database where datname='lsm_db'"`) do set "EXISTE=%%E"
if "%EXISTE%"=="1" (
  echo  La base lsm_db YA EXISTE en esta computadora.
  choice /c SN /m " Reemplazarla por la copia de lsm.backup"
  if errorlevel 2 goto cancelado
  "%PSQL%" -q -d postgres -c "DROP DATABASE lsm_db WITH (FORCE)" || goto error
)

rem 4. Crear la base y cargar la copia
echo  Creando la base lsm_db...
"%PSQL%" -q -d postgres -c "CREATE DATABASE lsm_db ENCODING 'UTF8' TEMPLATE template0" || goto error
echo  Cargando lsm.backup...
"%PGRESTORE%" --no-owner -d lsm_db "%~dp0lsm.backup" || goto error

rem 5. Revisar que quedo completa
for /f "usebackq delims=" %%R in (`call "%PSQL%" -d lsm_db -Atc "select (select count(*) from information_schema.tables where table_schema='lsm' and table_type='BASE TABLE') || ' tablas, ' || (select count(*) from lsm.sena) || ' senas, ' || (select count(*) from lsm.palabra) || ' palabras'"`) do set "RESUMEN=%%R"
echo  Revisando: %RESUMEN%

rem 6. Dejar lista la conexion del Backend
if exist "%~dp0..\Backend\" (
  > "%~dp0..\Backend\conexion.txt" (
    echo PGHOST=localhost
    echo PGPORT=5432
    echo PGDATABASE=lsm_db
    echo PGUSER=postgres
    echo PGPASSWORD=%PGPASSWORD%
  )
  echo  Conexion guardada en Backend\conexion.txt
)
echo.
echo  LISTO. Ahora da doble clic en INICIAR_TODO.bat
goto fin

:sinpostgres
echo  No se encontro PostgreSQL. Instala PostgreSQL 18 y vuelve a intentar.
goto fin
:sinconexion
echo  No se pudo conectar. Revisa que PostgreSQL este encendido (services.msc) y la contraseña.
goto fin
:cancelado
echo  Cancelado: no se cambio nada.
goto fin
:error
echo  Ocurrio un error. No cierres esta ventana: toma una foto del mensaje de arriba.
:fin
echo.
pause
