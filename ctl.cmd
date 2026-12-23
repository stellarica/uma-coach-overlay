@echo off
rem Control the running daemon, e.g. from a hotkey: ctl.cmd toggle feed
call "%~dp0run.cmd" ctl %*
