@echo off
setlocal
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH=%~dp0..\..\runtime"
set "PY=%USERPROFILE%\.dsh\binaries\python\versions\3.13.12\python.exe"
"%PY%" -c "import yt_dlp_ejs; import curl_cffi; from yt_dlp.version import __version__; print('yt-dlp', __version__, '/ curl_cffi', curl_cffi.__version__)" || exit /b 1
"%PY%" -m unittest discover -s "%~dp0..\..\scripts\tests" -v
exit /b %errorlevel%
