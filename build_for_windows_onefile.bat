@echo off
chcp 65001 >nul
echo ========================================================
echo   OmniFinder (万象探索) - 生成单文件绿色便携版 EXE
echo ========================================================
echo.

echo 正在构建独立单文件 EXE (所有依赖、UI与引擎均压入单个 .exe)...
pyinstaller --noconfirm --onefile --windowed ^
    --name="OmniFinder" ^
    --add-data="sniffer_magic.py;." ^
    --add-data="downloader.py;." ^
    --add-data="sniffer_engine.py;." ^
    --add-data="video_extractor.py;." ^
    --add-data="vip_parser.py;." ^
    --add-data="resource_searcher.py;." ^
    --add-data="player_server.py;." ^
    --add-data="i18n.py;." ^
    --add-data="http_client.py;." ^
    --add-data="monkey_runtime.py;." ^
    --add-data="bright_unlocker.py;." ^
    --add-data="autonomous_agent.py;." ^
    --add-data="semantic_reasoner.py;." ^
    --add-data="stream_vision_analyzer.py;." ^
    --add-data="play_engine.py;." ^
    --add-data="assets;assets" ^
    --hidden-import="lxml" ^
    main_ui.py

echo.
if exist "dist\OmniFinder.exe" (
    echo [完成] 独立的单文件 EXE 已生成在: dist\OmniFinder.exe
    echo 这个单个 exe 文件你可以直接发送给任何人，双击就能直接运行！
)
echo ========================================================
pause
