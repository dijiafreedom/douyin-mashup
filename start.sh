#!/bin/bash
# 一键启动：抖音带券混剪网页版
cd "$(dirname "$0")"
python3 -c "import requests" 2>/dev/null || pip install -r requirements.txt
python3 web_ui.py
