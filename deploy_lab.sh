#!/bin/bash
# Set up the VLA server on lab (v2 design, docs/architecture). Lab is managed with Robert's
# Ansible project: this script is the reference for what that needs, and works standalone.
#
#   ./deploy_lab.sh          push this branch, update lab's checkout, env and service, restart it
#
# What lab needs:
#   - ~/pythonprojects/marty-v1 on this branch (the vla_server package)
#   - ~/pythonprojects/marty-v1-vla (the policy code; read-only to us, we never change it)
#   - conda env marty-vla-server: marty-v1-vla's requirements.txt, then marty-v1 installed
#     editable over the marty-gym it pins. Separate from training's env on purpose.
#   - ~/marty-vla/policy.pth: link the checkpoint to serve (e.g. from a Beekeeper run)
#   - port 5570/tcp open to the LAN (ufw is active on lab)
#   - user unit marty-vla.service, enabled, with linger so it starts at boot without a login
#   - the RTX 3060 as the inference card; the server refuses to start on any other
set -e

HOST=lab
BRANCH=$(git rev-parse --abbrev-ref HEAD)
REMOTE=$(git remote get-url origin)

git push origin "$BRANCH"

ssh "$HOST" bash -s -- "$BRANCH" "$REMOTE" <<'REMOTE_SCRIPT'
set -e
BRANCH=$1; REMOTE=$2
source ~/anaconda3/etc/profile.d/conda.sh

[ -d ~/pythonprojects/marty-v1 ] || git clone -q "$REMOTE" ~/pythonprojects/marty-v1
cd ~/pythonprojects/marty-v1
git fetch -q origin && git checkout -q "$BRANCH" && git pull -q --ff-only origin "$BRANCH"

conda env list | grep -q '^marty-vla-server ' || conda create -q -y -n marty-vla-server python=3.12
conda activate marty-vla-server
pip install -q -r ~/pythonprojects/marty-v1-vla/requirements.txt
pip install -q -e ~/pythonprojects/marty-v1

mkdir -p ~/marty-vla ~/.config/systemd/user
[ -e ~/marty-vla/policy.pth ] || echo "WARNING: link a checkpoint to ~/marty-vla/policy.pth before the service can load"

sudo ufw allow from 192.168.1.0/24 to any port 5570 proto tcp comment 'marty VLA inbox' >/dev/null
sudo loginctl enable-linger "$USER"

cp marty-vla.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable -q marty-vla
systemctl --user restart marty-vla
git log --oneline -1
systemctl --user --no-pager status marty-vla | head -3
REMOTE_SCRIPT
