@echo off
setlocal
cd /d "%~dp0" || exit /b 1

set "DE_DEV=%LOCALAPPDATA%\Digital-Employee-dev"
set "DE_TOOLS=%DE_DEV%\toolchain"
set "DE_CONDA=D:\Anaconda_envs\envs\Digital-Employee"
set "PATH=%DE_TOOLS%\node-v26.12.1-win-x64;%DE_TOOLS%\pnpm-12.15.0;%DE_CONDA%;%DE_CONDA%\Library\bin;%DE_CONDA%\Scripts;%PATH%"

set "HERMES_DESKTOP_HERMES_ROOT=%CD%"
set "HERMES_DESKTOP_PYTHON=%DE_CONDA%\python.exe"
set "HERMES_HOME=%DE_DEV%\tenant-dev-home"
set "HERMES_DESKTOP_USER_DATA_DIR=%DE_DEV%\tenant-dev-electron"
set "ELECTRON_OVERRIDE_DIST_PATH=%DE_TOOLS%\electron-verified"

rem Git for Windows may be installed outside Program Files with only cmd\ on PATH.
if not defined HERMES_GIT_BASH_PATH for %%G in (git.exe) do (
    if not "%%~$PATH:G"=="" if exist "%%~dp$PATH:G..\bin\bash.exe" set "HERMES_GIT_BASH_PATH=%%~dp$PATH:G..\bin\bash.exe"
)

rem Keep an explicit service origin intact. The managed development instance
rem uses a separate account directory so 8010 logins and profiles stay intact.
if not defined HERMES_SAAS_ORIGIN if exist "saas\api\.env.local" (
    powershell.exe -NoProfile -File "%~dp0scripts\start-zeroth-api.ps1"
    if errorlevel 1 exit /b 1
    set "HERMES_SAAS_ORIGIN=http://127.0.0.1:8012"
    set "HERMES_SAAS_MODELS=1"
    set "HERMES_DESKTOP_USER_DATA_DIR=%DE_DEV%\tenant-dev-electron-8012"
    set "HERMES_HOME=%DE_DEV%\tenant-dev-home-8012"
)

if not exist "apps\desktop\node_modules\electron\index.js" (
    pnpm.exe install --frozen-lockfile --trust-lockfile || exit /b 1
)
if not exist "apps\desktop\node_modules\electron\path.txt" (
    >"apps\desktop\node_modules\electron\path.txt" <nul set /p "=electron.exe"
)
pnpm.exe --dir apps/desktop run dev
