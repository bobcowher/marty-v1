"""Marty as MCP tools, over stdio: see the bench through the wrist camera, go to saved poses,
and run a task on the VLA policy and follow it. Works with any MCP client, e.g.

    claude mcp add marty -- /path/to/env/bin/python -m marty_mcp [--station http://lab.local:8090]

Everything goes through the station's web API, so the only port it needs is the station's.
"""
import argparse

from marty_mcp.server import build


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--station', default='http://lab.local:8090', help="the station's address")
    build(p.parse_args().station).run('stdio')


if __name__ == '__main__':
    main()
