@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not defined QNS_DIST_DIR set "QNS_DIST_DIR=dist"
python -m PyInstaller --noconfirm --onefile --windowed --noupx --name QuickNumSnap --paths . --specpath build --workpath build --distpath "%QNS_DIST_DIR%" quick_num_snap\windows_entry.py
set "build_result=%errorlevel%"
popd
exit /b %build_result%
