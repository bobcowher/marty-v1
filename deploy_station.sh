#!/bin/bash
# Update the station on lab (http://lab.local:8090) and restart it.
#
#   ./deploy_station.sh            push the current branch, then deploy it on lab
#   ./deploy_station.sh v2         deploy origin/v2 as it is on GitHub (nothing is pushed)
#
# lab's checkout (/opt/marty-station/src) and venv (/opt/marty-station/env) are
# owned by robertcowher, so only the restart needs sudo. lab_server's Ansible
# set them up once and never touches them again, so nothing there undoes this.
# The unit's command line (--robot, --port, --root) is the one thing that lives
# in lab_server, in roles/station/templates/marty-station.service.j2.
#
# Install with the venv's own pip, as below: a plain `pip` as robertcowher can
# count packages in ~/.local as installed, and the service can't see /home.
set -e

HOST=${STATION_HOST:-lab}
CURRENT=$(git rev-parse --abbrev-ref HEAD)
BRANCH=${1:-$CURRENT}

if [ "$BRANCH" = "$CURRENT" ]; then
    if [ -n "$(git status --porcelain -- station marty_client marty_gym pyproject.toml)" ]; then
        echo "WARNING: uncommitted station changes won't be deployed."
    fi
    git push origin "$BRANCH"
fi

ssh "$HOST" "cd /opt/marty-station/src \
    && git fetch -q origin \
    && git checkout -q $BRANCH \
    && git pull -q --ff-only origin $BRANCH \
    && /opt/marty-station/env/bin/pip install -q --disable-pip-version-check -e '.[station]' \
    && sudo systemctl restart marty-station \
    && git log --oneline -1"

# It says "Connected to marty.local" or "Waiting for marty.local" within a few seconds.
sleep 5
ssh "$HOST" "systemctl is-active marty-station && journalctl -u marty-station -n 3 --no-pager -o cat"
