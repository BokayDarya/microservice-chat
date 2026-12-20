@echo off
rem ============================================================================
rem Файл запуска проекта «Микросервисный Чат» (Nginx + FastAPI + PostgreSQL)
rem ============================================================================

rem Включаем кодировку UTF-8 для корректного отображения русского текста в консоли
chcp 65001 >nul
setlocal
title Запуск проекта: Микросервисный Чат

rem Переходим в директорию, в которой находится этот скрипт
cd /d "%~dp0"

echo ============================================================
echo   Запуск проекта "Микросервисный Чат"
echo ============================================================
echo.

rem 1. Проверяем, установлен ли и запущен ли Docker Desktop
docker info >nul 2>&1
if errorlevel 1 (
    echo [ОШИБКА] Docker не запущен или не установлен.
    echo Пожалуйста, запустите Docker Desktop, дождитесь его готовности и запустите этот файл снова.
    echo.
    pause
    exit /b 1
)

rem 2. Определяем доступную команду Docker Compose (v2 или v1)
docker compose version >nul 2>&1
if not errorlevel 1 (
    set "COMPOSE_CMD=docker compose"
) else (
    docker-compose --version >nul 2>&1
    if not errorlevel 1 (
        set "COMPOSE_CMD=docker-compose"
    ) else (
        echo [ОШИБКА] Не найдена утилита docker compose / docker-compose.
        echo.
        pause
        exit /b 1
    )
)

rem 3. Собираем образы и запускаем все контейнеры в фоновом режиме
echo [1/3] Сборка и запуск контейнеров ^(Nginx, FastAPI, PostgreSQL^)...
%COMPOSE_CMD% up --build -d
if errorlevel 1 (
    echo.
    echo [ОШИБКА] Не удалось запустить контейнеры. Проверьте вывод выше.
    echo.
    pause
    exit /b 1
)

rem 4. Ждем, пока сервер начнет отвечать на http://localhost (до 30 секунд)
echo.
echo [2/3] Ожидание готовности сервера на http://localhost ...
powershell -NoProfile -Command "$ready = $false; for ($i = 0; $i -lt 30; $i++) { try { $r = Invoke-WebRequest -Uri 'http://localhost' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { $ready = $true; break } } catch {}; Start-Sleep -Seconds 1 }; if (-not $ready) { exit 1 }"
if errorlevel 1 (
    echo [ПРЕДУПРЕЖДЕНИЕ] Сервер запускается дольше обычного, но контейнеры уже стартовали.
    echo Попробуйте обновить страницу в браузере через несколько секунд.
) else (
    echo Сервер успешно запущен и отвечает!
)

rem 5. Автоматически открываем веб-интерфейс чата в браузере по умолчанию
echo.
echo [3/3] Открытие чата в браузере...
start "" "http://localhost"

:menu
echo.
echo ============================================================
echo   Проект запущен!
echo   Адрес чата:        http://localhost
echo   Логин админа:      admin
echo   Пароль админа:     1111
echo ============================================================
echo   [S] Остановить проект ^(%COMPOSE_CMD% down^)
echo   [L] Показать логи контейнеров ^(Ctrl+C для возврата^)
echo   [Q] Закрыть окно ^(проект продолжит работать в фоне^)
echo ============================================================
echo.

choice /c SLQ /n /m "Выберите действие [S/L/Q]: "
if errorlevel 3 goto :keep_running
if errorlevel 2 goto :show_logs
if errorlevel 1 goto :stop_project

:show_logs
echo.
echo Просмотр логов ^(нажмите Ctrl+C, чтобы вернуться в меню^)...
%COMPOSE_CMD% logs -f
goto :menu

:stop_project
echo.
echo Остановка контейнеров...
%COMPOSE_CMD% down
echo Проект остановлен.
echo.
pause
exit /b 0

:keep_running
echo.
echo Проект оставлен работающим в фоне по адресу http://localhost
echo Чтобы остановить его позже, выполните в папке chat_project команду: %COMPOSE_CMD% down
echo.
exit /b 0
