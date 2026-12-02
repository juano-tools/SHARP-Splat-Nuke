"""Fotos de set con COLMAP, sin Nuke: python tests/colmap_test.py <carpeta temporal> [colmap.exe]

Una sala sintética (piso y tres paredes con textura) vista por un track que avanza (cámara y lente conocidos) y por
fotos desde otros lados con otro lente. colmap.place tiene que dejar las fotos donde se sacaron, sin mover el track.
"""

import os
import struct
import sys
import time
import zlib

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "nuke"))
from sharp_splat import colmap, core  # noqa: E402

PLANES = [  # (eje normal, valor, ejes de la textura, límites de esos ejes)
    (1, 0.0, (0, 2), ((-8, 8), (-12, 8))),   # piso
    (2, -12.0, (0, 1), ((-8, 8), (0, 8))),   # pared del fondo
    (0, -8.0, (2, 1), ((-12, 8), (0, 8))),   # izquierda
    (0, 8.0, (2, 1), ((-12, 8), (0, 8))),    # derecha
]


def texture(seed, n=1024):
    """Ruido 1/f: manchas de todos los tamaños, como una superficie real (SIFT encuentra puntos a toda escala)."""
    rng = np.random.default_rng(seed)
    k = np.hypot(*np.meshgrid(np.fft.fftfreq(n), np.fft.fftfreq(n)))
    t = np.real(np.fft.ifft2(np.fft.fft2(rng.normal(size=(n, n))) / np.maximum(k, 1.0 / n)))
    return np.clip((t - t.mean()) / (3 * t.std()) * 0.5 + 0.5, 0, 1)


TEX = [texture(i) for i in range(len(PLANES))]


def render(R, C, f, w, h):
    """Imagen en gris de la sala desde una cámara de Nuke (mira a -Z, Y arriba; fila 0 arriba)."""
    x, y = np.meshgrid(np.arange(w) + 0.5 - w / 2, h / 2 - (np.arange(h) + 0.5))
    D = np.stack([x / f, y / f, -np.ones_like(x)], -1).reshape(-1, 3) @ np.asarray(R).T
    best, img = np.full(len(D), np.inf), np.full(len(D), 0.5)
    for (ax, val, (a, b), (ra, rb)), tex in zip(PLANES, TEX):
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (val - C[ax]) / D[:, ax]
        P = C + t[:, None] * D
        hit = (t > 0) & (t < best) & (P[:, a] >= ra[0]) & (P[:, a] <= ra[1]) & (P[:, b] >= rb[0]) & (P[:, b] <= rb[1])
        n = len(tex)
        i = ((P[hit, a] - ra[0]) / 20.0 * n).astype(int) % n
        j = ((P[hit, b] - rb[0]) / 20.0 * n).astype(int) % n
        img[hit], best[hit] = tex[i, j], t[hit]
    return (img.reshape(h, w) * 255).astype(np.uint8)


def png(path, img):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    h, w = img.shape
    raw = b"".join(b"\x00" + row.tobytes() for row in img)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def main(tmp, exe):
    work = os.path.join(tmp, "colmap_test_%d" % int(time.time()))
    os.makedirs(os.path.join(work, "images"))
    W, H, F = 960, 540, 900.0
    frames = {}
    for t in range(30):  # el track: avanza y gira un poco
        R, C = core.rot_zxy(-8, -10 + 0.6 * t, 0), np.array([-3 + 0.2 * t, 1.5 + 0.02 * t, 5 - 0.05 * t])
        name = "cuadro_%04d.png" % (1001 + t)
        png(os.path.join(work, "images", name), render(R, C, F, W, H))
        frames[name] = core.nuke_to_colmap(R, C)
    truth, photos = {}, []
    for i, (rx, ry, C) in enumerate([(-5, 25, (4, 1.2, 2)), (-15, -40, (-5, 2.5, -2)), (-20, 10, (0, 4, 0)),
                                     (-10, 60, (5, 1.8, -4))]):
        p = os.path.join(tmp, "foto_%d.png" % i)
        R = core.rot_zxy(rx, ry, 0)
        png(p, render(R, np.array(C, float), 650.0, 800, 600))
        photos.append(p)
        truth[p] = (R, np.array(C, float))
    t0 = time.time()
    placed, points, left = colmap.place(exe, work, frames, (W, H), F, photos, lambda f, m: print("  %3d%% %s" % (100 * f, m)))
    print("RESULT %d de %d fotos en %.0f s, %d puntos; sin colocar: %s" % (len(placed), len(photos), time.time() - t0,
                                                                          len(points), left))
    P = np.array(points)
    inside = (P[:, 1] > -0.2) & (P[:, 1] < 8.2) & (abs(P[:, 0]) < 8.2) & (P[:, 2] > -12.2) & (P[:, 2] < 8.2)
    print("RESULT puntos dentro de la sala: %.1f %%" % (100 * inside.mean()))
    assert inside.mean() > 0.95, "los puntos tienen que quedar en el mundo del track"
    assert len(placed) >= 3, "tenía que colocar al menos 3 de las 4 fotos"
    for p, (path, qt, (fx, fy, cx, cy), (w, h)) in sorted(placed.items()):
        R, C = core.colmap_to_nuke(qt)
        R0, C0 = truth[p]
        ang = np.degrees(np.arccos(np.clip((np.trace(R0.T @ R) - 1) / 2, -1, 1)))
        print("RESULT %s: posición %.3f m, giro %.2f°, focal %.1f (650), centro %.1f %.1f de %d x %d, %s"
              % (os.path.basename(p), np.linalg.norm(C - C0), ang, fx, cx, cy, w, h, os.path.isfile(path)))
        assert np.linalg.norm(C - C0) < 0.1 and ang < 0.5 and abs(fx / 650 - 1) < 0.02 and os.path.isfile(path)
        assert abs(cx - w / 2) < 1 and abs(cy - h / 2) < 1, "el centro óptico tiene que quedar al medio"
    assert not os.path.isdir(os.path.join(work, "images")), "las copias de los cuadros se borran"
    print("RESULT OK en", work)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else colmap.find())
