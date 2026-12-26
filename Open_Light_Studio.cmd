@echo off
setlocal
if not defined BLENDER_EXE if exist "%ProgramFiles%\Blender Foundation\Blender 5.2\blender.exe" set "BLENDER_EXE=%ProgramFiles%\Blender Foundation\Blender 5.2\blender.exe"
if not defined BLENDER_EXE for %%B in (blender.exe) do set "BLENDER_EXE=%%~$PATH:B"
if not defined BLENDER_EXE if exist "D:\3D\Blender\blender-5.2.2-windows-x64\blender.exe" set "BLENDER_EXE=D:\3D\Blender\blender-5.2.2-windows-x64\blender.exe"
if not exist "%BLENDER_EXE%" (
    echo Set BLENDER_EXE to your Blender 5.2 executable.
    pause
    exit /b 1
)
set "SHOT=Ember"
if /i "%~1"=="Azure" set "SHOT=Azure"
if /i "%~1"=="Lilac" set "SHOT=Lilac"
if /i "%~1"=="Jade" set "SHOT=Jade"
if not exist "%~dp0Studio16\%SHOT%.blend" (
    if not exist "%~dp0Studio16\%SHOT%_base.blend" (
        echo Baking %SHOT% volumes ...
        "%BLENDER_EXE%" -b --factory-startup --disable-autoexec --python-exit-code 1 --python "%~dp0tests\v16\study.py" -- --study %SHOT%
        if errorlevel 1 goto fail
    )
    echo Applying the 1.6.0 cloud material ...
    "%BLENDER_EXE%" -b --factory-startup --disable-autoexec --python-exit-code 1 --python "%~dp0tests\v16\render.py" -- --study %SHOT% --mode save
    if errorlevel 1 goto fail
)
start "" "%BLENDER_EXE%" --factory-startup --disable-autoexec "%~dp0Studio16\%SHOT%.blend" --python "%~dp0start.py" --python "%~dp0tests\v16\view.py"
exit /b 0
:fail
echo Example generation failed. Check the Blender log above.
pause
exit /b 1
