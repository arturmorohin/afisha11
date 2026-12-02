"""Проверка исходных палитр прототипа; не заменяет GUI или скриншоты."""
import ast
from pathlib import Path


def test_prototype_palette_contrast_for_text_and_feedback():
    path = Path(__file__).resolve().parents[2] / 'ux/prototype/app/theme.py'
    root = ast.parse(path.read_text(encoding='utf8'))
    palettes = next(ast.literal_eval(node.value) for node in root.body
                    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'PALETTES' for t in node.targets))
    def luminance(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in channels]
        return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))
    for palette in palettes.values():
        for fg, bg in [('text', 'card'), ('text2', 'card'), ('primary', 'bg'),
                       ('on_button', 'button'), ('error_fg', 'card'), ('text', 'bg')]:
            a, b = luminance(palette[fg]), luminance(palette[bg])
            assert (max(a, b) + 0.05) / (min(a, b) + 0.05) >= 4.5, (fg, bg)
