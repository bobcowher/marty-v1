"""Claude's eyes at the bench: marty's wrist camera and saved poses as MCP tools, over stdio.

    claude mcp add marty -- /path/to/env/bin/python -m marty_mcp [--robot lab.local]

It talks to the station's relay on lab by default, so marty's WiFi still carries one camera
stream; --robot marty.local goes straight to marty when no station is running.
"""
import argparse

from marty_mcp.server import build


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--robot', default='lab.local', help="the station's relay, or marty itself")
    build(p.parse_args().robot).run('stdio')


if __name__ == '__main__':
    main()
