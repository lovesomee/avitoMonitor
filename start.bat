@echo off
cd /d "%~dp0"
chcp 65001 >nul

:: Проверяем установлен ли streamlit
py -c "import streamlit" 2>nul
if errorlevel 1 (
    echo ============================================
    echo   Первый запуск: установка зависимостей...
    echo ============================================
    echo.
    echo [1/2] Устанавливаем Python-пакеты...
    py -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo ОШИБКА: не удалось установить пакеты.
        echo Убедитесь, что Python установлен и доступен в PATH.
        pause
        exit /b 1
    )
    echo.
    echo [2/2] Устанавливаем браузер Playwright (Chromium)...
    py -m playwright install chromium
    if errorlevel 1 (
        echo.
        echo ОШИБКА: не удалось установить браузер.
        pause
        exit /b 1
    )
    echo.
    echo Установка завершена!
    echo.
)

echo Запуск Avito Monitor...
py -m streamlit run app.py
pause
