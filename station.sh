#!/bin/bash
# Run the station on this machine: ./station.sh [--robot marty.local] [--no-gripper] [--root dataset]
# Then open http://localhost:8090. Start it in any order: it waits for marty and for a pad,
# and says when each arrives or drops. Ctrl+C stops it (the arm stops on its own within 0.1 s).
set -e
cd "$(dirname "$0")"
source ~/anaconda3/etc/profile.d/conda.sh
conda activate marty-v1
exec python -m station "$@"
