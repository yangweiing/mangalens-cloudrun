#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="mangalens"
REGION="us-central1"
GEMINI_MODEL="${GEMINI_MODEL:-gemini-3.5-flash-lite}"
GEMINI_FALLBACK_MODELS="${GEMINI_FALLBACK_MODELS:-gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash,gemini-3.6-flash}"

echo "=========================================="
echo "  MangaLens -> Google Cloud Run 一键部署"
echo "=========================================="

PROJECT_ID="$(gcloud config get-value project 2>/dev/null || true)"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "当前未选择 Google Cloud 项目，以下是你账号下的项目："
  gcloud projects list --format="table(projectId,name)"
  echo ""
  read -rp "请输入要部署的 Project ID: " PROJECT_ID
  gcloud config set project "${PROJECT_ID}"
fi

echo "使用项目: ${PROJECT_ID}"
echo "部署区域: ${REGION} (享受 Cloud Run 免费额度)"

echo ""
read -rsp "请输入你的 GEMINI_API_KEY (输入时不会显示): " GEMINI_API_KEY
echo ""
if [[ -z "${GEMINI_API_KEY}" ]]; then
  echo "错误：GEMINI_API_KEY 不能为空。请到 https://aistudio.google.com/apikey 获取。"
  exit 1
fi

read -rp "设置访问密钥 ACCESS_TOKEN (直接回车将自动生成随机密钥): " ACCESS_TOKEN
if [[ -z "${ACCESS_TOKEN}" ]]; then
  ACCESS_TOKEN="$(openssl rand -hex 12)"
  echo "已自动生成 ACCESS_TOKEN: ${ACCESS_TOKEN}"
fi

echo ""
echo "[1/2] 启用所需的 Google Cloud API (首次可能需要 1 分钟)..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com

echo ""
echo "[2/2] 正在云端构建镜像并部署到 Cloud Run (首次含 OCR 模型打包约需 3-4 分钟)..."
gcloud run deploy "${SERVICE_NAME}" \
  --source . \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --memory 2Gi \
  --cpu 2 \
  --timeout 60 \
  --concurrency 8 \
  --min-instances 0 \
  --max-instances 3 \
  --set-env-vars "GEMINI_API_KEY=${GEMINI_API_KEY},ACCESS_TOKEN=${ACCESS_TOKEN},GEMINI_MODEL=${GEMINI_MODEL},GEMINI_FALLBACK_MODELS=${GEMINI_FALLBACK_MODELS},DEFAULT_MODE=manga"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --region "${REGION}" --format='value(status.url)')"

echo ""
echo "=========================================="
echo "  部署成功！请保存以下信息到 iPhone 快捷指令"
echo "=========================================="
echo "接口地址 (URL):   ${SERVICE_URL}/translate"
echo "请求头 (Header):  X-Access-Token: ${ACCESS_TOKEN}"
echo "健康检查:         ${SERVICE_URL}/health"
echo "=========================================="
