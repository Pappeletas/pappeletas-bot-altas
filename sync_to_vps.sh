#!/usr/bin/env bash
set -e

cd /Users/jcbpappeletas/Pappeletas/bots/bot-altas

echo "📦 1. Empaquetando código actualizado (SIN .env ni base de datos)..."
tar -czf /tmp/bot_altas_update.tar.gz alta_colectivo Dockerfile docker-compose.yml requirements.txt

echo "📤 2. Subiendo actualización al VPS (187.33.147.88)... (introduce la contraseña si te la pide)"
scp /tmp/bot_altas_update.tar.gz root@187.33.147.88:/root/pappeletas-bot-altas/

echo "🚀 3. Descomprimiendo y reconstruyendo el contenedor en el VPS..."
ssh root@187.33.147.88 "cd /root/pappeletas-bot-altas && tar -xzf bot_altas_update.tar.gz && rm bot_altas_update.tar.gz && docker compose up -d --build"

echo "🎉 ¡VPS actualizado y pappeletas-bot-altas reiniciado correctamente!"
