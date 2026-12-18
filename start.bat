@echo off
rem 위젯 실행. 창이 전혀 안 뜨게 하려면 start.vbs 를 더블클릭한다.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (start "" ".venv\Scripts\pythonw.exe" widget.py) else (start "" uv run pythonw widget.py)
