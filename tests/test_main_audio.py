"""main.py must not hold the speaker: pygame (for marty's own pad) opens the default audio
output on init, and with the MAX98357A that's the speaker, so voice playback got
'Device or resource busy' (2026-12-14). SDL's audio driver is set to dummy first."""
import ast
import os

MAIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'main.py')


def test_sdl_audio_is_off_before_pygame_loads():
    tree = ast.parse(open(MAIN).read())
    dummy_at = pygame_at = None
    for node in tree.body:
        src = ast.unparse(node)
        if dummy_at is None and 'SDL_AUDIODRIVER' in src and "'dummy'" in src:
            dummy_at = node.lineno
        if pygame_at is None and isinstance(node, (ast.Import, ast.ImportFrom)) and 'pygame' in src:
            pygame_at = node.lineno
    assert dummy_at is not None and pygame_at is not None and dummy_at < pygame_at
