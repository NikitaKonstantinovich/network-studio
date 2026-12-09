"""Portable SVG export of accuracy vs identical recovery budgets."""
from pathlib import Path

STYLES = {
    "stdp": ("STDP", "#2474aa", "", 6),
    "astdp": ("A-STDP", "#af5825", "8 5", 4),
    "calcium": ("ODE + STDP", "#177356", "2 4", 2),
}


def plot(path, curves, normalized, title):
    width, height = 720, 370
    left, right, top, bottom = 76, 690, 73, 290
    budget = max(row["images"] for rows in curves.values() for row in rows)
    def xy(images, accuracy):
        return left + (right-left)*images/budget, bottom - (bottom-top)*accuracy/100
    def label(x, y, text, anchor="start", size=14):
        return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}">{text}</text>'
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
             f'<title>{title}</title>', '<rect width="100%" height="100%" fill="white"/>',
             '<g font-family="Arial, sans-serif" fill="#172a39">',
             label(left, 29, title, size=20), label(left, 56, "Точность на тестовой выборке, %", size=13)]
    for percent in range(0,101,20):
        _, y = xy(0, percent)
        parts += [f'<path d="M {left} {y:.1f} H {right}" stroke="#d9e1e5"/>',
                  label(left-9, y+5, percent, "end")]
    for step in range(5):
        images = round(budget*step/4)
        x, _ = xy(images, 0)
        parts.append(label(x, bottom+23, f"{images:,}".replace(",", " "), "middle"))
    parts.append(label((left+right)/2, bottom+48, "Предъявлено обучающих изображений", "middle"))
    for index, (rule, rows) in enumerate(curves.items()):
        name, color, dashes, radius = STYLES[rule]
        lx = left + index * 164
        stroke = f'stroke="{color}" stroke-width="2.2"'
        if dashes:
            stroke += f' stroke-dasharray="{dashes}"'
        parts.extend([f'<path d="M {lx} 358 h 29" {stroke}/>', label(lx+36, 362, name, size=13)])
        coords = [xy(0, normalized)] + [xy(row["images"], row.get("accuracy_percent", row.get("mean_percent")))
                                         for row in rows]
        points = " ".join(f"{x:.1f},{y:.1f}" for x,y in coords)
        parts.append(f'<polyline fill="none" points="{points}" {stroke}/>')
        for x,y in coords:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="white" stroke="{color}" stroke-width="1.5"/>')
    parts.append("</g></svg>")
    Path(path).write_text("\n".join(parts), encoding="utf-8")
