@echo off
rem פותח את מסך החיפוש בדפדפן. לסגירה: סגור את החלון הזה.
chcp 65001 >nul
python "%~dp0ebay_scanner.py" --serve
pause
