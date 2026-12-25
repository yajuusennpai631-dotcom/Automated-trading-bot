@echo off
chcp 65001 > nul
cd /d %~dp0
echo 自動売買BOT v2（仮想売買専用）を起動します...
echo ブラウザが開いたらダッシュボードが表示されます。終了はこの画面で Ctrl+C です。
where py > nul 2>&1
if %errorlevel%==0 (
  py bot.py serve
) else (
  python bot.py serve
)
pause
