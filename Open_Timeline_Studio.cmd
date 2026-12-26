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
if not exist "%~dp0Studio15\Timeline.blend" (
    if not exist "%~dp0Studio14\Summer.blend" (
        echo Generating the base Summer example ...
        "%BLENDER_EXE%" -b --factory-startup --disable-autoexec --python-exit-code 1 --python "%~dp0tests\v14\showcases.py" -- --only Summer
        if errorlevel 1 goto fail
    )
    echo Generating the animated sun and wind example ...
    "%BLENDER_EXE%" -b --factory-startup --disable-autoexec --python-exit-code 1 --python "%~dp0tests\v15\demo.py"
    if errorlevel 1 goto fail
)
start "" "%BLENDER_EXE%" --factory-startup --disable-autoexec "%~dp0Studio15\Timeline.blend" --python "%~dp0start.py"
exit /b 0
:fail
echo Example generation failed. See the Blender log above.
pause
exit /b 1
