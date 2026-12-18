"""Time the policy on one GPU before it is allowed to drive the arm. Moves nothing.

    python -m tools.time_policy --checkpoint PATH [--gpu 3060] [--shard SHARD.npz] [--n 50]

Loads marty-v1-vla's Agent exactly as the VLA server does, builds observations from a
recorded shard's frames, and times fresh predictions (the action queue is emptied before
each call, so every call runs the model). The model runs once per execute_steps control
steps; a prediction slower than one control period stalls the arm on that step.
"""
import argparse
import glob
import io
import os
import time

import numpy as np

from vla_server.gpu import check_gpu, use_gpu


def load(shard_path, n):
    """(n observations spread over the shard, its task text, its control rate in Hz)."""
    from PIL import Image
    d = np.load(shard_path, allow_pickle=True)
    jpeg, offs = d['camera_jpeg'], d['camera_jpeg_offsets']  # each read once: npz members re-read
    pos, vel = d['joint_pos'], d['joint_vel']
    obs = []
    for i in np.linspace(0, len(offs) - 2, n).astype(int):
        img = np.asarray(Image.open(io.BytesIO(jpeg[offs[i]:offs[i + 1]].tobytes())).convert('RGB'))
        obs.append({'camera_scene': img, 'joint_pos': pos[i], 'joint_vel': vel[i]})
    return obs, str(d['task_description']), float(d['control_hz'])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--vla-repo', default='~/pythonprojects/marty-v1-vla')
    p.add_argument('--checkpoint', required=True)
    p.add_argument('--gpu', default='3060')
    p.add_argument('--shard', default=None, help='default: the newest shard under /data/datasets/marty-v1')
    p.add_argument('--n', type=int, default=50)
    args = p.parse_args(argv)

    use_gpu(args.gpu)
    from vla_server.__main__ import load_agent
    shard = args.shard or max(glob.glob('/data/datasets/marty-v1/*/shard_*.npz'), key=os.path.getmtime)
    obs, prompt, hz = load(shard, args.n + 3)
    agent = load_agent(args.vla_repo, args.checkpoint)
    card = check_gpu(args.gpu)
    agent.reset_policy()
    agent.vlm.model.eval()

    times = []
    for k, o in enumerate(obs):
        agent.action_queue = []
        t0 = time.perf_counter()
        agent.get_action(o, prompt)
        if k >= 3:  # the first calls warm up kernels
            times.append((time.perf_counter() - t0) * 1000)

    period = 1000 / hz
    med, p95 = np.median(times), np.percentile(times, 95)
    print(f"card: {card}")
    print(f"shard: {shard} (recorded at {hz:g} Hz: {period:.0f} ms per step)")
    print(f"prediction: median {med:.0f} ms, p95 {p95:.0f} ms, max {max(times):.0f} ms over {len(times)}")
    print(f"model runs every {agent.execute_steps} steps; "
          + ("keeps up" if p95 <= period else f"p95 is over one step ({period:.0f} ms): the arm stalls on those steps"))


if __name__ == '__main__':
    main()
