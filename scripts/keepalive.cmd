@echo off
REM 下载器登录态每日体检 + 到期前自动从 Chrome CDP 同步（计划任务 BiliDownloader-Keepalive）
"C:\Users\kangdy\.dsh\binaries\python\versions\3.13.12\python.exe" "C:\Users\kangdy\.dsh\skills\video_music_downloader\scripts\cookies.py" check --auto --quiet >> "%USERPROFILE%\.dsh\video-downloader\keepalive.log" 2>&1
