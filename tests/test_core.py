"""Pruebas del nucleo, sin Nuke: python tests/test_core.py (necesita numpy)."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "nuke"))
from sharp_splat import core  # noqa: E402


def test_floor_orient():
    """Piso sintetico inclinado + ruido + una pared: tiene que devolver los angulos y la altura."""
    rng = np.random.default_rng(1)
    rx, rz, h = 13.0, -3.0, 1.6
    a, g = np.radians(rx), np.radians(rz)
    Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    Rz = np.array([[np.cos(g), -np.sin(g), 0], [np.sin(g), np.cos(g), 0], [0, 0, 1]])
    M = Rx @ Rz  # cámara -> mundo
    floor = np.c_[rng.uniform(-5, 5, 20000), np.full(20000, -h), rng.uniform(-30, -2, 20000)]
    wall = np.c_[np.full(8000, 3.0), rng.uniform(-h, 4, 8000), rng.uniform(-30, -2, 8000)]
    W = np.r_[floor, wall] + rng.normal(0, 0.01, (28000, 3))
    got = core.floor_orient(W @ M, np.ones(len(W)))  # W @ M = mundo -> cámara (M ortogonal)
    assert np.allclose(got, (rx, rz, h), atol=0.2), got  # grados y metros, con ruido de 1 cm


def test_floor_missing():
    P = np.c_[np.zeros(500), np.full(500, 2.0), np.full(500, -5.0)]  # todo sobre la cámara
    try:
        core.floor_orient(P, np.ones(500))
    except RuntimeError:
        return
    raise AssertionError("tenía que fallar sin piso")


def test_lens_from_metadata():
    # metadata real de un Venice 2: sensor en micras, lente sin datos
    sony = {"exr/sony/camera/ImageSensorEffectiveWidth": "22589", "exr/sony/camera/ImageSensorEffectiveHeight": "12713",
            "exr/sony/lens/LensAttributes": "Unknown", "exr/sony/camera/ShutterSpeedTime": "1 / 50"}
    f, fb, note = core.lens_from_metadata(sony, 3840, 2160)
    assert f is None and abs(fb - 22.589) < 1e-6 and "OJO" not in note, (f, fb, note)
    f, fb, note = core.lens_from_metadata(dict(sony, **{"exr/lens/FocalLength": "35mm",
                                                        "exr/lens/FocalLength35mmEquiv": "50"}), 3840, 1600)
    assert f == 35 and "OJO" in note, (f, fb, note)  # ignora el equivalente y avisa del recorte
    assert core.lens_from_metadata({}, 1920, 1080) == (None, None, "sin datos de lente ni sensor")


def test_euler_roundtrip():
    for ang in [(10, 20, 30), (-80, 170, -5), (0, 0, 0), (45, -90 + 1e-3, 12)]:
        R = core.rot_zxy(*ang)
        assert np.allclose(core.rot_zxy(*core.euler_zxy(R)), R, atol=1e-9), ang
    # medido en Nuke 17.1: Axis ZXY (30, 40, 50) -> primera columna de la world_matrix
    assert np.allclose(core.rot_zxy(30, 40, 50)[:, 0], [0.7386, 0.6634, -0.1198], atol=1e-4)


def test_keep_outputs(tmp):
    out, dest = os.path.join(tmp, "output").replace("\\", "/"), os.path.join(tmp, "carpeta", "script").replace("\\", "/")
    os.makedirs(out)
    stem = out + "/sharp_N_f1001_v002_179"
    files = {s: stem + s for s in (".ply", "_nuke.ply", "_nuke_preview.ply", "_nuke_plate_scene_linear.0001.exr",
                                   "_nuke_proxy_mesh.obj", "_nuke_camera.nk")}
    for s, p in files.items():
        with open(p, "w") as f:
            f.write("x" if s != "_nuke_camera.nk" else 'file_path "%s"\n file "%s"\n' % (files["_nuke.ply"], files["_nuke_proxy_mesh.obj"]))
    other = out + "/sharp_N_f1001_v002_180_nuke.ply"  # otra corrida: no se toca
    open(other, "w").close()
    new, vstem = core.keep_outputs({"nk": files["_nuke_camera.nk"], "ply": files["_nuke.ply"], "obj": files["_nuke_proxy_mesh.obj"]}, dest)
    assert sorted(os.listdir(out)) == [os.path.basename(other)], os.listdir(out)
    assert all(os.path.isfile(new[k]) and new[k].startswith(dest) for k in ("nk", "ply", "obj"))
    nk = open(new["nk"]).read()
    assert new["ply"] in nk and new["obj"] in nk and out not in nk
    assert vstem == dest + "/sharp_N_f1001_v002_179" and len(core.version_files(vstem)) == 3


def test_merge_plys(tmp):
    rng = np.random.default_rng(1)
    dt = [(n, "<f4") for n in ("x", "y", "z", "f_dc_0", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3")]

    def write(name, n):
        a = np.zeros(n, dt)
        for k, _ in dt:
            a[k] = rng.normal(size=n)
        q = np.stack([a["rot_%d" % i] for i in range(4)], 1)
        q /= np.linalg.norm(q, axis=1, keepdims=True)
        for i in range(4):
            a["rot_%d" % i] = q[:, i]
        p = os.path.join(tmp, name)
        with open(p, "wb") as f:
            f.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % n
                     + "".join("property float %s\n" % k for k, _ in dt) + "end_header\n").encode())
            a.tofile(f)
        return p, a

    def mat(q):  # (w, x, y, z) -> matriz
        w, x, y, z = q
        return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                         [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                         [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])

    (pa, a), (pb, b) = write("a.ply", 50), write("b.ply", 30)
    Ra, Rb = core.rot_zxy(10, 175, -20), core.rot_zxy(-5, 40, 3)  # el primero, casi media vuelta
    dst = os.path.join(tmp, "juntos.ply")
    assert core.merge_plys([(pa, Ra, 0.4, [1, 2, 3]), (pb, Rb, 2.0, [-4, 0, 1])], dst, [(100.0, (64, 64))] * 2, 0) == (80, 0)  # tolerancia 0 = quedan todos
    _, m = core._ply_raw(dst)
    for src, part, R, s, T in ((a, m[:50], Ra, 0.4, [1, 2, 3]), (b, m[50:], Rb, 2.0, [-4, 0, 1])):
        P = np.stack([src["x"], src["y"], src["z"]], 1)
        assert np.allclose(np.stack([part["x"], part["y"], part["z"]], 1), s * P @ R.T + T, atol=1e-4)
        assert np.allclose(part["scale_1"], src["scale_1"] + np.log(s), atol=1e-5) and np.allclose(part["opacity"], src["opacity"])
        for i in (0, 7):
            q0, q1 = [src["rot_%d" % k][i] for k in range(4)], [part["rot_%d" % k][i] for k in range(4)]
            assert np.allclose(mat(q1), R @ mat(q0), atol=1e-4)


def test_matchmove_scale():
    # escena en el espacio de la cámara de SHARP y un track que la ve igual, a otra escala y en otra pose
    rng = np.random.default_rng(0)
    W, H, f_px = 1920, 1080, 1000.0
    z = rng.uniform(3, 20, 20000)
    P = np.c_[(rng.uniform(0, W, z.size) - W / 2) * z / f_px, (rng.uniform(0, H, z.size) - H / 2) * z / f_px, -z]
    R0, T0, s0 = core.rot_zxy(5, 30, -3), np.array([2.0, 1.6, -4.0]), 0.4
    M = np.eye(4)
    M[:3, :3], M[:3, 3] = 2 * R0, T0  # world_matrix con escala: cam_pose la quita
    R, T = core.cam_pose(M.ravel())
    assert np.allclose(R, R0) and np.allclose(T, T0)
    pick = rng.choice(z.size, 500, replace=False)
    Pw = s0 * P[pick] * rng.normal(1, 0.02, (500, 1)) @ R0.T + T0  # 2 % de ruido a lo largo del rayo
    Pw[:50] += rng.normal(0, 3, (50, 3))  # 10 % de puntos malos
    u, v = W / 2 + f_px * P[:, 0] / z, H / 2 + f_px * P[:, 1] / z
    s, mad, n = core.scale_from_points(u, v, z, Pw, R, T, f_px, (W, H))
    assert abs(s / s0 - 1) < 0.02 and n > 400, (s, mad, n)
    try:
        core.scale_from_points(u, v, z, Pw[:5], R, T, f_px, (W, H))
        raise AssertionError("con 5 puntos tenía que fallar")
    except RuntimeError:
        pass


def test_floor_scale():
    rx, rz, h, s0 = 3.0, -2.0, 1.5, 0.4
    Rl = core.rot_zxy(rx, 0, rz)  # deja el piso de SHARP horizontal
    R = core.rot_zxy(0, 40, 0) @ Rl  # el track gira la escena en Y: el piso sigue horizontal
    s, tilt = core.floor_scale(R, np.array([3.0, h * s0, -1.0]), (rx, rz, h))
    assert abs(s - s0) < 1e-9 and tilt < 1e-6, (s, tilt)
    _, tilt = core.floor_scale(core.rot_zxy(10, 0, 0) @ Rl, np.array([0, 1.0, 0]), (rx, rz, h))
    assert abs(tilt - 10) < 1e-6, tilt
    try:
        core.floor_scale(R, np.array([0, -1.0, 0]), (rx, rz, h))
        raise AssertionError("con la cámara bajo Y=0 tenía que fallar")
    except RuntimeError:
        pass


def test_card_at_point():
    """Pared girada y un piso, vistos por una cámara girada: centro en la superficie, normal correcta,
    borde de abajo horizontal en la pared, y spin gira en el plano."""
    rng = np.random.default_rng(3)
    W, H, f = 3840, 2160, 3000.0
    cam_R, cam_pos = core.rot_zxy(5, 20, -2), np.array([1.0, 1.6, 4.0])

    def surface(n_true, p0, pick, r=150):
        def hit(u, v):
            d = cam_R @ np.array([(u - W / 2) / f, (v - H / 2) / f, -1])
            return cam_pos + ((p0 - cam_pos) @ n_true) / (d @ n_true) * d
        ang = rng.uniform(0, 2 * np.pi, 2000)
        rad = r * np.sqrt(rng.uniform(0, 1, 2000))
        P = np.array([hit(pick[0] + a * np.cos(b), pick[1] + a * np.sin(b)) for a, b in zip(rad, ang)])
        P += rng.normal(0, 0.005, P.shape)
        P[:30] += cam_R @ np.array([0, 0, -3.0])  # algo de fondo detrás
        return P, hit(*pick)

    n_wall = core.rot_zxy(0, 35, 0) @ np.array([0, 0, 1.0])
    P, center = surface(n_wall, cam_pos + cam_R @ np.array([0, 0, -6.0]), (2000, 1100))
    card = core.card_at_point(P, cam_pos, cam_R, f, (W, H), (2000, 1100))
    R = core.rot_zxy(*card["rotate"])
    assert np.allclose(card["translate"], center, atol=0.02), (card["translate"], center)
    assert R[:, 2] @ n_wall > 0.999 and abs(R[1, 0]) < 1e-6 and card["fit"] > 0.9, (R, card)  # borde horizontal
    spun = core.rot_zxy(*core.card_at_point(P, cam_pos, cam_R, f, (W, H), (2000, 1100), spin=30)["rotate"])
    assert abs(np.degrees(np.arccos(np.clip(spun[:, 0] @ R[:, 0], -1, 1))) - 30) < 1e-6

    # punto en el borde de una pared chica delante de otra grande: gana la de adelante, no la dominante
    P_front, center = surface(n_wall, cam_pos + cam_R @ np.array([0, 0, -6.0]), (2000, 1100), r=40)
    P_back, _ = surface(np.array([0, 0, 1.0]), cam_pos + cam_R @ np.array([0, 0, -15.0]), (2000, 1100), r=150)
    card = core.card_at_point(np.r_[P_front, P_back], cam_pos, cam_R, f, (W, H), (2000, 1100), radius_px=150)
    assert np.allclose(card["translate"], center, atol=0.05) and core.rot_zxy(*card["rotate"])[:, 2] @ n_wall > 0.99, card
    # letrero chico de frente delante de una pared oblicua que llena la región: gana el letrero
    n_sign = cam_R @ np.array([0, 0, 1.0])
    P_sign, center = surface(n_sign, cam_pos + cam_R @ np.array([0, 0, -20.0]), (2000, 1100), r=35)
    n_obl = cam_R @ core.rot_zxy(0, 80, 0) @ np.array([0, 0, 1.0])  # pared casi paralela al rayo
    P_wall, _ = surface(n_obl, cam_pos + cam_R @ np.array([0, 0, -21.0]), (2000, 1100), r=150)
    card = core.card_at_point(np.r_[P_sign, P_wall], cam_pos, cam_R, f, (W, H), (2000, 1100), radius_px=50)  # objeto chico: radio chico
    assert np.allclose(card["translate"], center, atol=0.1) and core.rot_zxy(*card["rotate"])[:, 2] @ n_sign > 0.98, card
    # un plano visto de canto (techo de auto a la altura de la cámara) no sirve de card
    fwd = cam_R @ np.array([0, 0, -1.0])
    fwd = np.array([fwd[0], 0, fwd[2]]) / np.hypot(fwd[0], fwd[2])
    roof = cam_pos + 20 * fwd  # a la altura de la cámara: se ve de canto
    edge = np.c_[rng.uniform(-1, 1, 800), np.zeros(800), rng.uniform(-1, 1, 800)] + roof
    d = cam_R.T @ (roof - cam_pos)
    pick = (W / 2 + f * d[0] / -d[2], H / 2 + f * d[1] / -d[2])
    try:
        core.card_at_point(edge, cam_pos, cam_R, f, (W, H), pick)
        raise AssertionError("tenía que rechazar el plano de canto")
    except RuntimeError:
        pass

    P, center = surface(np.array([0, 1.0, 0]), np.array([0, 0, 0.0]), (1900, 300))  # piso en Y=0
    card = core.card_at_point(P, cam_pos, cam_R, f, (W, H), (1900, 300))
    assert abs(card["translate"][1]) < 0.02 and core.rot_zxy(*card["rotate"])[1, 2] > 0.999, card

    # medidas del set: sin enderezar, el punto sigue a la pose y la escala del mundo (la caché de update_measure lo supone)
    P, _ = surface(n_wall, cam_pos + cam_R @ np.array([0, 0, -6.0]), (2000, 1100))
    raw = core.card_at_point(P, cam_pos, cam_R, f, (W, H), (2000, 1100), upright=False)
    Rw, s, T = core.rot_zxy(10, -40, 3), 2.5, np.array([3.0, -1.0, 7.0])
    moved = core.card_at_point(s * P @ Rw.T + T, s * Rw @ cam_pos + T, Rw @ cam_R, f, (W, H), (2000, 1100), upright=False)
    assert np.allclose(moved["translate"], s * Rw @ np.array(raw["translate"]) + T, atol=1e-4), (moved, raw)


def test_overlap_keep():
    """Pared en z=-10 vista por A (en x=0) y B (en x=4, girada 5° hacia A); una card en z=-5 tapa la pared
    para A (que inventa la pared detrás) y queda fuera del cuadro de B. Al juntar: cada zona de la pared queda
    una sola vez, de la cámara que la ve más cerca; detrás de la card queda la de B; la card y lo que solo ve
    una cámara quedan."""
    rng = np.random.default_rng(5)
    W = H = 1000
    f = 1000.0
    poses = [(np.eye(3), 1.0, np.zeros(3)), (core.rot_zxy(0, 5, 0), 1.0, np.array([4.0, 0, 0]))]

    def shoot(R, T, card):
        g = np.stack(np.meshgrid(np.arange(2, W, 4), np.arange(2, H, 4)), -1).reshape(-1, 2)
        d = np.c_[(g - W / 2) / f, -np.ones(len(g))] @ R.T  # rayos en el mundo
        wall = T + ((-10 - T[2]) / d[:, 2])[:, None] * d
        on_card = T + ((-5 - T[2]) / d[:, 2])[:, None] * d
        hit = card & np.all(np.abs(on_card[:, :2]) < 0.5, 1)
        hid = wall[hit] + d[hit] * rng.normal(0, 0.2, (hit.sum(), 1))  # la pared que inventa detrás de la card
        X = np.r_[np.where(hit[:, None], on_card, wall), hid]
        P = ((X - T) @ R) * (1 + rng.normal(0, 0.01, (len(X), 1)))  # al espacio de la cámara, con ruido en el rayo
        return P, np.r_[np.where(hit, 1, 0), np.full(len(hid), 2)]  # 0 pared visible, 1 card, 2 inventado

    (Pa, ta), (Pb, tb) = shoot(*poses[0][::2], True), shoot(*poses[1][::2], False)
    ka, kb = core.overlap_keep([Pa, Pb], poses, [(f, (W, H))] * 2, 0.1)
    xa, xb = Pa[(ta == 0) & ka], (Pb @ poses[1][0].T + poses[1][2])[(tb == 0) & kb]
    count = lambda lo, hi, y: tuple(int(((x[:, 0] > lo) & (x[:, 0] < hi) & (np.abs(x[:, 1]) < y)).sum()) for x in (xa, xb))  # noqa: E731
    assert ka[ta == 1].all(), "la card la ve solo A: queda"
    assert ka[ta == 2].mean() < 0.01, "lo que A inventa detrás de la card lo ve B: sale (salvo lo que el ruido deja detrás de la pared de B)"
    for (lo, hi, y), who in (((-4.5, -2.5, 9), "A"), ((-0.8, 0.8, 0.8), "B"), ((1.1, 1.8, 9), "A"), ((2.2, 4.0, 9), "B")):
        na, nb = count(lo, hi, y)
        assert (nb <= 0.02 * na if who == "A" else na <= 0.02 * nb) and na + nb > 0, (lo, hi, who, na, nb)
    assert ka.sum() + kb.sum() < 0.75 * (len(Pa) + len(Pb)), "la zona que ven las dos tiene que quedar una vez"


def test_depth_field(tmp):
    """SHARP ve una pared con la profundidad torcida (un 15 % de lado a lado) y escala 0,5; los puntos del track
    están bien. El campo corrige la torcedura (no la escala, que la pone el mundo) y la copia corregida se ve igual
    desde la cámara de SHARP."""
    rng = np.random.default_rng(2)
    W, H, f = 1920, 1080, 1500.0
    g = np.stack(np.meshgrid(np.arange(2, W, 4), np.arange(2, H, 4)), -1).reshape(-1, 2).astype(float)
    ray = np.c_[(g - [W / 2, H / 2]) / f, -np.ones(len(g))]
    true = ray * (8 + 2 * g[:, 1:] / H)  # pared inclinada, en el mundo = cámara del track (R = I, T = 0)
    warp = 0.5 * (1 + 0.15 * (g[:, :1] / W - 0.5))  # la torcedura de SHARP
    P = true * warp * (1 + rng.normal(0, 0.005, (len(g), 1)))
    tr = rng.choice(len(g), 2000, replace=False)
    pu, pv, lr = core.track_ratios(g[:, 0], g[:, 1], -P[:, 2], true[tr], np.eye(3), np.zeros(3), f, (W, H))
    field = core.depth_field(pu, pv, lr, (W, H), 0.03)
    before = np.median(np.abs(lr - np.median(lr)))
    after = np.median(np.abs(lr - np.median(lr) - field(pu, pv)))
    assert after < 0.25 * before, (before, after)

    dt = [(n, "<f4") for n in ("x", "y", "z", "scale_0", "scale_1", "scale_2")]
    a = np.zeros(len(P), dt)
    a["x"], a["y"], a["z"] = P.T
    src, dst = os.path.join(tmp, "warp.ply"), os.path.join(tmp, "warp_prof.ply")
    with open(src, "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(a)
                  + "".join("property float %s\n" % k for k, _ in dt) + "end_header\n").encode())
        a.tofile(fh)
    core.correct_ply(src, dst, field, f, (W, H))
    b = core._ply_raw(dst)[1]
    Q = np.stack([b["x"], b["y"], b["z"]], 1).astype(float)
    assert np.allclose(core._project(Q, f, (W, H))[0], g[:, 0], atol=1e-2), "desde la cámara de SHARP se ve igual"
    assert np.allclose(b["scale_0"] - a["scale_0"], np.log(Q[:, 2] / P[:, 2]), atol=1e-5)
    k = np.median(-true[:, 2] / -Q[:, 2])  # lo que queda es solo la escala global
    assert np.median(np.abs(np.log(-true[:, 2] / -Q[:, 2] / k))) < 0.25 * np.median(np.abs(np.log(warp[:, 0] / np.median(warp))))


def test_splat_normals(tmp):
    """Piso (y = -1,5) y pared (z = -8) vistos por la cámara de SHARP, con ruido de profundidad: normales hacia
    arriba en el piso y hacia la cámara en la pared, también junto a la esquina; la copia con normales conserva el resto."""
    rng = np.random.default_rng(4)
    W, H, f = 1920, 1080, 1500.0
    g = np.stack(np.meshgrid(np.arange(1, W, 2), np.arange(1, H, 2)), -1).reshape(-1, 2).astype(float)
    ray = np.c_[(g - [W / 2, H / 2]) / f, -np.ones(len(g))]
    t_floor = np.where(ray[:, 1] < 0, -1.5 / np.minimum(ray[:, 1], -1e-9), np.inf)
    t = np.minimum(t_floor, 8.0)  # la pared tapa el piso que queda detrás
    P = ray * (t * (1 + rng.normal(0, 0.004, len(g))))[:, None]
    floor = t_floor < 8.0
    N = core.splat_normals(P, f, (W, H))
    up, front = N[floor] @ [0, 1, 0], N[~floor] @ [0, 0, 1]
    assert np.median(up) > 0.97 and np.median(front) > 0.97, (np.median(up), np.median(front))
    near = np.abs(P[:, 1] + 1.5) < 0.3  # junto a la esquina
    assert np.percentile(np.where(floor, N @ [0, 1, 0], N @ [0, 0, 1])[near & (np.abs(P[:, 2] + 8) < 1.5)], 25) > 0.8

    dt = [(k, "<f4") for k in ("x", "y", "z", "f_dc_0", "opacity")]
    a = np.zeros(len(P), dt)
    a["x"], a["y"], a["z"] = P.T
    a["opacity"] = 3
    src, dst = os.path.join(tmp, "luz_src.ply"), os.path.join(tmp, "luz.ply")
    with open(src, "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(a)
                  + "".join("property float %s\n" % k for k, _ in dt) + "end_header\n").encode())
        a.tofile(fh)
    core.add_normals(src, dst, f, (W, H))
    b = core._ply_raw(dst)[1]
    assert b.dtype.names[-3:] == ("nx", "ny", "nz") and np.array_equal(b["x"], a["x"]) and np.array_equal(b["opacity"], a["opacity"])
    P32 = np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64)  # el PLY guarda float32
    assert np.allclose(np.stack([b["nx"], b["ny"], b["nz"]], 1), core.splat_normals(P32, f, (W, H)))


def test_preview_ply(tmp):
    """Gris medio ACEScg 0.18 -> Rec.709 de pantalla ~0.49; un rojo HDR se recorta a 1; el resto no cambia."""
    path = os.path.join(tmp, "c.ply")
    C0 = core.SH_C0
    dc = lambda rgb: [(c - 0.5) / C0 for c in rgb]
    pts = np.array([(0, 0, -1, *dc((0.18, 0.18, 0.18)), 1.0), (0, 0, -2, *dc((8.0, 0.0, 0.0)), 1.0)],
                   dtype=[(n, "<f4") for n in ("x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2", "opacity")])
    with open(path, "wb") as f:
        f.write(b"ply\nformat binary_little_endian 1.0\nelement vertex 2\n" +
                b"".join(b"property float %s\n" % n.encode() for n in pts.dtype.names) + b"end_header\n")
        pts.tofile(f)
    with open(core.preview_ply(path), "rb") as f:
        b = np.frombuffer(f.read().split(b"end_header\n", 1)[1], dtype=pts.dtype)
    col = 0.5 + C0 * np.stack([b["f_dc_%d" % i] for i in range(3)], 1)
    assert np.allclose(col[0], 0.18 ** (1 / 2.4), atol=0.01) and abs(col[1, 0] - 1) < 1e-4, col
    assert b["z"].tolist() == [-1, -2] and b["opacity"].tolist() == [1, 1]


def test_equiv_focal():
    # 18 mm sobre 22,59 mm de ancho en UHD = el mismo FOV que pide SHARP en equivalente diagonal
    f = core.equiv_focal(18, 22.589, 3840, 2160)
    assert abs(f - 18 / 22.589 * 3840 * 43.2666 / np.hypot(3840, 2160)) < 1e-9


def test_read_ply(tmp):
    path = os.path.join(tmp, "t.ply")
    pts = np.array([(1, 2, -3, 0.5), (4, 5, -6, -1.0)], dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("opacity", "<f4")])
    with open(path, "wb") as f:
        f.write(b"ply\nformat binary_little_endian 1.0\nelement vertex 2\nproperty float x\nproperty float y\n"
                b"property float z\nproperty float opacity\nend_header\n")
        pts.tofile(f)
    P, op = core.read_ply(path)
    assert P.tolist() == [[1, 2, -3], [4, 5, -6]] and op.tolist() == [0.5, -1.0]


def test_crop_ply(tmp):
    """La caja va en el mundo (escala 2 y subido 1 m): queda el splat cercano y el conteo del header calza."""
    src, dst = os.path.join(tmp, "s.ply"), os.path.join(tmp, "s_crop.ply")
    pts = np.array([(0, 0, -1, 0.5), (0, 0, -500, 0.5)], dtype=[(n, "<f4") for n in ("x", "y", "z", "opacity")])
    with open(src, "wb") as f:
        f.write(b"ply\nformat binary_little_endian 1.0\nelement vertex 2\nproperty float x\nproperty float y\n"
                b"property float z\nproperty float opacity\nend_header\n")
        pts.tofile(f)
    R, T = core.rot_zxy(0, 0, 0), [0, 1, 0]
    W = core.to_world(core.read_ply(src)[0], R, 2.0, T)
    assert W.tolist() == [[0, 1, -2], [0, 1, -1000]]
    assert core.crop_ply(src, dst, [-1, 0, -10, 1, 2, 0], R, 2.0, T) == (1, 2)
    P, _ = core.read_ply(dst)
    assert P.tolist() == [[0, 0, -1]]
    near = np.array([[0, 0, -d] for d in (1, 2, 3, 4)] + [[0, 0, -1000]], float)
    assert core.fit_box(near, [0, 0, 0]) == [0, 0, -4, 0, 0, -1]  # el lejano queda fuera


SPLAT = ["x", "y", "z", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2",
         "rot_0", "rot_1", "rot_2", "rot_3"]


def _splats(path, rows):
    """PLY de splats como el de SHARP-HDR (SH 0): rows = [(x, y, z, opacidad logit, log escala x3), ...]."""
    a = np.zeros(len(rows), dtype=[(n, "<f4") for n in SPLAT])
    for i, (x, y, z, op, s0, s1, s2) in enumerate(rows):
        a[i] = (x, y, z, 0.1, 0.2, 0.3, op, s0, s1, s2, 1, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(a)
                 + "".join("property float %s\n" % n for n in SPLAT) + "end_header\n").encode())
        a.tofile(f)
    return path


def test_inside_shape():
    """Las 8 formas de FieldShape en su espacio, movidas por la matriz que da Tcl (por filas, traslación al final)."""
    move = core.shape_matrix("{1 0 0 5} {0 1 0 0} {0 0 1 0} {0 0 0 1}")
    assert move[3] == 5 and len(move) == 16
    rz90 = [0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]  # gira 90° en Z: el eje Y de la forma queda en -X
    ident = list(np.eye(4).ravel())
    cases = [  # (forma, puntos dentro, puntos fuera)
        (dict(shape="sphere", radius=1, matrix=move), [(5.5, 0, 0)], [(6.5, 0, 0), (0, 0, 0)]),
        (dict(shape="box", bounds=[-0.5] * 3 + [0.5] * 3, matrix=list(np.diag([2, 2, 2, 1.0]).ravel())),
         [(0.9, -0.9, 0.9)], [(1.1, 0, 0)]),
        (dict(shape="ellipsoid", bounds=[-2, -1, -1, 2, 1, 1], matrix=ident), [(1.9, 0, 0)], [(0, 1.1, 0), (1.5, 0.8, 0)]),
        (dict(shape="cylinder", radius=0.5, height=2, matrix=rz90), [(0.9, 0, 0), (-0.9, 0.4, 0)], [(0, 0.9, 0), (1.1, 0, 0)]),
        (dict(shape="cone", radius=1, top_radius=0, height=2, matrix=ident), [(0.4, -0.5, 0)], [(0.4, 0.5, 0), (0, 1.1, 0)]),
        (dict(shape="torus", radius=2, minor_radius=0.3, matrix=ident), [(2, 0, 0), (0, 0.2, -2)], [(0, 0, 0), (2, 0.4, 0)]),
        (dict(shape="line_segment", radius=0.2, point_a=[0, 0, 0], point_b=[0, 2, 0], matrix=ident),
         [(0.1, 1, 0), (0, -0.15, 0)], [(0.1, 2.3, 0), (0.3, 1, 0)]),
        (dict(shape="plane", matrix=move), [(9, -0.1, 3)], [(9, 0.1, 3)]),
    ]
    for shape, yes, no in cases:
        got = core.inside_shape(np.array(yes + no, float), shape)
        assert got.tolist() == [True] * len(yes) + [False] * len(no), (shape["shape"], got)


def test_matte_ply(tmp):
    """Blanco dentro de la forma (en el mundo del nodo: escala 2, subido 1 m), negro fuera; lo demás intacto."""
    src = _splats(os.path.join(tmp, "m.ply"), [(0, 0, -1, 0.5, -3, -3, -3), (0, 0, -5, 0.7, -2, -2, -2)])
    ball = dict(shape="sphere", radius=0.5, matrix=core.shape_matrix("{1 0 0 0} {0 1 0 1} {0 0 1 -2} {0 0 0 1}"))
    dst = os.path.join(tmp, "m_matte.ply")
    assert core.matte_ply(src, dst, ball, core.rot_zxy(0, 0, 0), 2.0, [0, 1, 0]) == (1, 2)  # el 1.º queda en (0, 1, -2)
    a, b = core._ply_raw(src)[1], core._ply_raw(dst)[1]
    color = 0.5 + core.SH_C0 * np.stack([b["f_dc_%d" % i] for i in range(3)], 1)
    assert np.allclose(color, [[1, 1, 1], [0, 0, 0]], atol=1e-6)
    assert all(np.array_equal(a[n], b[n]) for n in SPLAT if not n.startswith("f_dc"))
    assert core.crop_ply(src, os.path.join(tmp, "m_crop.ply"), ball, core.rot_zxy(0, 0, 0), 2.0, [0, 1, 0]) == (1, 2)


def test_decimate_ply(tmp):
    """Quedan los más visibles (opacidad x área de los dos ejes mayores), en el orden del archivo."""
    rows = [(i, 0, 0, op, s, s, -9) for i, (op, s) in enumerate([(5, -4), (5, -1), (-5, 0), (0, -1), (5, -2)])]
    src = _splats(os.path.join(tmp, "d.ply"), rows)
    dst = os.path.join(tmp, "d_proxy.ply")
    assert core.decimate_ply(src, dst, 2) == (2, 5)
    assert core.read_ply(dst)[0][:, 0].tolist() == [1, 3]  # el 2 es grande pero casi transparente
    try:
        core.decimate_ply(src, dst, 5)
    except RuntimeError:
        return
    raise AssertionError("un proxy del mismo tamaño tenía que fallar")


def test_colmap_pose():
    """Nuke -> COLMAP -> Nuke da la misma cámara, y un punto delante de la cámara de Nuke (-Z, Y arriba) queda
    delante en COLMAP (+Z, Y abajo)."""
    R, C = core.rot_zxy(-12, 130, 7), np.array([1.5, 2.0, -3.0])
    qt = core.nuke_to_colmap(R, C)
    R2, C2 = core.colmap_to_nuke(qt)
    assert np.allclose(R2, R) and np.allclose(C2, C)
    P = C + R @ [0.3, 0.2, -5.0]
    Rw = core.colmap_to_nuke(qt)[0] @ np.array(core.FLIP_YZ, float)  # cámara COLMAP -> mundo
    assert np.allclose(Rw.T @ P + qt[4:], [0.3, -0.2, 5.0])


def test_colmap_gauge():
    """COLMAP 4.2 devuelve el track normalizado (medido: escala 1,68 y desplazamiento, giros iguales): se recupera
    la escala y el desplazamiento; si el track cambió de forma o giró, falla."""
    from sharp_splat import colmap
    poses = [(core.rot_zxy(-8, -10 + 3 * t, 0), np.array([-3 + 0.2 * t, 1.5, 5 - 0.05 * t])) for t in range(10)]
    frames = {"c%d" % i: core.nuke_to_colmap(R, C) for i, (R, C) in enumerate(poses)}
    norm = lambda bend=0.0: {"c%d" % i: (core.nuke_to_colmap(R, 1.68 * C + [0, -3, -6.9] + [0, bend * i * i, 0]), 1)  # noqa: E731
                             for i, (R, C) in enumerate(poses)}
    s, d = colmap._gauge(frames, norm())
    assert abs(s - 1.68) < 1e-9 and np.allclose(d, [0, -3, -6.9])
    for bad in (norm(bend=0.01), {**norm(), "c3": (core.nuke_to_colmap(core.rot_zxy(0, 1, 0), poses[3][1]), 1)}):
        try:
            colmap._gauge(frames, bad)
        except RuntimeError:
            continue
        raise AssertionError("un track deformado o girado tenía que fallar")



def test_comfy_missing_package():
    """Un nodo que falta en ComfyUI se traduce al paquete que hay que instalar."""
    from sharp_splat import comfy
    body = b'{"error": {"message": "Node \'SharpHDR_Predict\' not found. The custom node may not be installed."}}'
    assert comfy._error(body).endswith("Instala ComfyUI-SHARP-HDR con ComfyUI Manager y reinicia ComfyUI.")
    assert "Instala" not in comfy._error(b'{"error": {"message": "Prompt has no outputs"}}')



def test_comfy_launch_command(tmp):
    """El comando para abrir ComfyUI sale igual que el de Comfy Desktop 2 para cada tipo de instalación."""
    import json
    from sharp_splat import comfy

    def touch(*parts):
        path = os.path.join(tmp, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").close()
        return path

    home = os.path.join(tmp, "Comfy Desktop")
    std = os.path.join(tmp, "Installs", "ComfyUI")
    py = touch("Installs", "ComfyUI", "ComfyUI", ".venv", "Scripts", "python.exe")
    touch("Installs", "ComfyUI", "ComfyUI", "main.py")
    yaml = touch("Comfy Desktop", "instance-model-paths", "inst-1.yaml")
    port_root = os.path.join(tmp, "Portable", "ComfyUI_windows_portable")
    touch("Portable", "ComfyUI_windows_portable", "python_embeded", "python.exe")
    touch("Portable", "ComfyUI_windows_portable", "ComfyUI", "main.py")
    installs = [
        {"id": "inst-0", "sourceId": "cloud", "lastLaunchedAt": 9},
        {"id": "inst-1", "sourceId": "standalone", "installPath": std, "status": "installed", "lastLaunchedAt": 5,
         "launchArgs": "--port 8000 --enable-manager", "useSharedInput": False, "inputDir": os.path.join(tmp, "in")},
        {"id": "inst-2", "sourceId": "portable", "installPath": os.path.join(tmp, "Portable"), "lastLaunchedAt": 1},
    ]
    with open(touch("Comfy Desktop", "installations.json"), "w") as f:
        json.dump(installs, f)
    with open(touch("Comfy Desktop", "settings.json"), "w") as f:
        json.dump({"outputDir": os.path.join(tmp, "out")}, f)

    argv, cwd = comfy._desktop2(home)  # la standalone: la nube no cuenta aunque sea la más reciente
    assert cwd == std and argv[:3] == [py, "-s", os.path.join("ComfyUI", "main.py")], argv
    assert argv[3:] == ["--port", "8000", "--enable-manager", "--extra-model-paths-config", yaml,
                        "--input-directory", os.path.join(tmp, "in"), "--output-directory", os.path.join(tmp, "out")], argv
    installs[1]["status"] = "installing"
    with open(os.path.join(home, "installations.json"), "w") as f:
        json.dump(installs, f)
    argv, cwd = comfy._desktop2(home)  # la portable, con los argumentos por defecto de Desktop
    assert cwd == port_root and argv[:4] == [os.path.join(port_root, "python_embeded", "python.exe"), "-s",
                                             os.path.join(port_root, "ComfyUI", "main.py"), "--windows-standalone-build"]
    assert comfy._from_folder(os.path.join(tmp, "Portable"))[1] == port_root  # SHARP_SPLAT_COMFYUI_DIR
    assert comfy._desktop1(os.path.join(tmp, "nada")) is None


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_"):
                fn(tmp) if fn.__code__.co_argcount else fn()
                print("ok", name)
