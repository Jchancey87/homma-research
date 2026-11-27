#!/bin/bash

# Prevent running as root
if [ "$EUID" -eq 0 ]; then
  echo "❌ Error: Do not run deploy.sh as root/sudo! Run it as the regular user."
  exit 1
fi

# --- Configuration ---
PROJECT_ROOT="/opt/trading-journal"
FRONTEND_DIR="$PROJECT_ROOT/frontend"
BACKEND_DIR="$PROJECT_ROOT/backend"
PM2_CONFIG="$PROJECT_ROOT/ecosystem.config.js"

echo "🚀 Starting Deployment..."

# 1. Pull latest changes
echo "📥 Pulling latest code from git..."
cd $PROJECT_ROOT
git pull

# 2. Update Backend (dependencies + Alembic schema migrations)
echo "🐍 Updating backend dependencies & running migrations..."
source $BACKEND_DIR/venv/bin/activate
pip install -r $BACKEND_DIR/requirements.txt
(cd "$BACKEND_DIR" && alembic upgrade head)
deactivate

# 3. Build Frontend
echo "🏗️  Building frontend..."
cd $FRONTEND_DIR
echo "NEXT_PUBLIC_API_URL=https://homma-research.homma.casa" > .env.local
export CI=true
npx pnpm@9 install --frozen-lockfile  # Ensures exact pinned packages are installed
export NEXT_PUBLIC_API_URL="https://homma-research.homma.casa"
npx pnpm@9 run build

# 4. Restart Services
echo "🔄 Restarting services with PM2..."
cd $PROJECT_ROOT
pm2 restart $PM2_CONFIG

echo "✅ Deployment Complete!"
