@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ============================================
echo  大肥鱼直推守护
echo  1) 先在直播伴侣点「开始直播」
echo  2) 本窗口会自动拉推流页并开始推流
echo  3) 下播后自动停止；Ctrl+C 退出
echo ============================================
python scripts\live_autopush.py
echo.
pause