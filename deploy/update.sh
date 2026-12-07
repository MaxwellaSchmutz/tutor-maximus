#!/bin/sh
set -eu
cd /opt/tutor/repo
git pull --ff-only origin main
sudo docker compose -p tutor -f deploy/ec2.yaml build math
sudo docker compose -p tutor -f deploy/ec2.yaml up -d --wait --wait-timeout 180
