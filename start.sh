#!/bin/zsh
# 《吹响！小唢呐》一键启动脚本
cd "$(dirname "$0")/server"
IP=$(ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1")
echo "=============================================="
echo "  吹响！小唢呐  预处理服务启动中"
echo "  电脑访问:  http://localhost:8787"
echo "  手机访问:  http://$IP:8787   (需同一WiFi)"
echo "=============================================="
mkdir -p /tmp/suona_numba /tmp/suona_pyc /tmp/suona_tmp
export NUMBA_CACHE_DIR=/tmp/suona_numba
export PYTHONPYCACHEPREFIX=/tmp/suona_pyc
export TMPDIR=/tmp/suona_tmp
# huggingface.co 在当前网络不可达，用镜像拉取 Demucs 模型（已缓存则无影响）
export HF_ENDPOINT=https://hf-mirror.com
exec ./venv/bin/python -B -m uvicorn app:app --host 0.0.0.0 --port 8787
