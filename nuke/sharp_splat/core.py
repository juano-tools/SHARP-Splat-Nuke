"""Lo que no depende de Nuke: lente desde metadata, workflow de ComfyUI, lectura del PLY y piso.

Convenciones de SHARP-HDR (flip_for_nuke): cámara en el origen mirando a -Z, Y arriba, metros.
"""

import os
import re

# Settings de SharpHDR_Predict, con el nombre del repo y su default. El tipo sale del default.
# Desde ISOLATION_FROM solo cuentan en modo "Aislar objeto".
SETTINGS = [
    ("opacity", 1.50), ("thickness", 1.15), ("sharpness", 0.30),
    ("export_proxy_obj", True), ("proxy_grid_res", 128),
    ("alpha_clip", 0.50), ("edge_erode", 2), ("black_clip", 0.105),
    ("prune_occluded", True), ("surface_depth_thickness", 1.15), ("far_clip", 1.45),
    ("max_splat_size", 1.70), ("depth_edge_inpaint", 6), ("depth_jump_threshold", 0.08),
    ("max_anisotropy", 3.20), ("edge_color_decontaminate", 4), ("grazing_cos_clip", 0.14),
]
ISOLATION_FROM = "alpha_clip"
MODES = ["Escena completa", "Aislar objeto (alpha)"]


# --- lente ------------------------------------------------------------------------------------

def equiv_focal(focal, filmback, width, height):
    """ComfyUI-Sharp lee focal_length_mm como equivalente 35 mm en la DIAGONAL (convert_focallength),
    no como focal sobre filmback_width_mm. Esto da el valor que reproduce focal/filmback reales."""
    return focal / filmback * width * 43.2666 / (width ** 2 + height ** 2) ** 0.5


def _mm(v):
    """Primer número del valor de metadata, en mm. Sony (RDD 18) guarda micras: > 1000 se divide."""
    m = re.search(r"-?\d+(?:\.\d+)?", str(v))
    x = float(m.group()) if m else 0.0
    return x / 1000.0 if x > 1000 else x


def lens_from_metadata(md, width, height):
    """(focal_mm o None, filmback_mm o None, nota) desde la metadata de cámara del plate.
    Asume que el cuadro completo es el área de sensor grabada; avisa si el aspecto no calza."""
    def pick(pattern, avoid=r"$^"):
        keys = sorted((k for k in md if re.search(pattern, k, re.I) and not re.search(avoid, k, re.I)),
                      key=lambda k: not re.search(r"effective|active", k, re.I))  # primero el área efectiva
        for k in keys:
            if _mm(md[k]) > 0:
                return _mm(md[k]), k
        return None, None
    focal, kf = pick(r"focal.?length", r"35|equiv")
    fb, kw = pick(r"(sensor|filmback|aperture).*width")
    fb_h, _ = pick(r"(sensor|filmback|aperture).*height")
    notes = []
    if fb:
        notes.append("filmback %.2f mm (%s)" % (fb, kw.split("/")[-1]))
        if fb_h and abs(fb / fb_h - float(width) / height) > 0.02 * width / height:
            notes.append("OJO: el aspecto del sensor no calza con la imagen (recorte?)")
    if focal:
        notes.append("focal %.1f mm (%s)" % (focal, kf.split("/")[-1]))
    return focal, fb, "; ".join(notes) or "sin datos de lente ni sensor"


# --- ComfyUI ----------------------------------------------------------------------------------

def build_workflow(exr, isolation, focal, filmback, prefix, colorspace, opts):
    from .comfy import Graph, out
    g = Graph()
    model = g.add("LoadSharpModel", precision="auto")
    img = g.add("LoadEXR", filepath=exr, tonemap="linear", image_load_cap=0,
                skip_first_images=0, select_every_nth=1)
    pred = g.add("SharpHDR_Predict", model=model, image=img,
                 mode="Object Isolation" if isolation else "Full Scene",
                 alpha=out(img, 1) if isolation else None, invert_alpha=False,  # LoadEXR: alpha derecho
                 focal_length_mm=float(focal), filmback_width_mm=float(filmback),
                 output_prefix=prefix, working_colorspace=colorspace, **opts)
    for i in (0, 6, 7):  # ply_path, nuke_script_path, proxy_obj_path, para leerlos del historial
        g.add("PreviewAny", source=out(pred, i))
    return g.nodes


def generate(exr, isolation, focal, filmback, prefix, colorspace, opts, progress=None):
    """Cualquier hilo. Devuelve {"nk", "ply", "obj"} con lo que escribio SHARP-HDR ("obj" puede faltar)."""
    from . import comfy
    comfy.wait_for_server(progress)
    if progress:
        progress(0.3, "SHARP (la primera vez baja y carga el modelo)...")
    # Sin cancelar a propósito: un /interrupt desincroniza el worker de comfy-env de ComfyUI-Sharp y la
    # corrida siguiente queda colgada (medido 2026-11-04).
    # shortcut: no se puede cancelar a mitad (~6 s); si comfy-env lo arregla, agregar /interrupt en comfy.run.
    hist = comfy.run(build_workflow(exr, isolation, focal, filmback, prefix, colorspace, opts))
    paths = {}
    for out in hist.get("outputs", {}).values():
        text = out.get("text")
        if text:
            f = str(text[0] if isinstance(text, (list, tuple)) else text)
            if os.path.isfile(f):
                paths[f.rsplit(".", 1)[-1].lower()] = f.replace("\\", "/")
    if "nk" in paths and "ply" in paths:
        return paths
    raise RuntimeError("SHARP-HDR no devolvió el .nk o el .ply (revisa la consola de ComfyUI).")


# --- archivos ---------------------------------------------------------------------------------

NK_SUFFIX = "_nuke_camera.nk"


def keep_outputs(paths, dest):
    """Mueve a dest lo que usa el nodo (el .nk de cámara, el PLY de splats y la malla proxy), con las rutas del .nk
    al día, y borra el resto de la corrida (PLY crudo, preview, plate reescrito: unos 155 MB). Devuelve las rutas
    nuevas y la raíz de la versión (todo lo suyo empieza así; el sello de tiempo de SHARP-HDR la hace única)."""
    import glob
    import shutil
    os.makedirs(dest, exist_ok=True)
    with open(paths["nk"], encoding="latin-1") as f:
        text = f.read()
    new = {}
    for k in ("ply", "obj"):
        if paths.get(k):
            new[k] = dest + "/" + os.path.basename(paths[k])
            shutil.move(paths[k], new[k])
            text = text.replace(paths[k], new[k])
    new["nk"] = dest + "/" + os.path.basename(paths["nk"])
    with open(new["nk"], "w", encoding="latin-1") as f:
        f.write(text)
    if os.path.abspath(new["nk"]) != os.path.abspath(paths["nk"]):
        os.remove(paths["nk"])
    if paths["nk"].endswith(NK_SUFFIX):
        for f in glob.glob(glob.escape(paths["nk"][:-len(NK_SUFFIX)]) + "*"):
            try:
                os.remove(f)
            except OSError:
                pass  # abierto en otro lado: queda en el output de ComfyUI
    return new, new["nk"][:-len(NK_SUFFIX)] if new["nk"].endswith(NK_SUFFIX) else os.path.splitext(new["ply"])[0]


def version_files(stem):
    import glob
    return glob.glob(glob.escape(stem) + "*")


# --- piso -------------------------------------------------------------------------------------

def read_ply(path):
    """xyz y opacity (logit) del PLY de SHARP-HDR (binario, un solo elemento vertex)."""
    import numpy as np
    types = {"float": "<f4", "double": "<f8", "uchar": "u1", "int": "<i4"}
    props = []
    with open(path, "rb") as f:
        while True:
            line = f.readline().decode("ascii").strip()
            if line.startswith("property"):
                props.append(line.split()[1:])
            if line == "end_header":
                break
        a = np.fromfile(f, dtype=[(n, types[t]) for t, n in props])
    return np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64), a["opacity"].astype(np.float64)


SH_C0 = 0.28209479177387814  # color = 0.5 + SH_C0 * f_dc
ACESCG_TO_REC709 = [[1.70505, -0.62179, -0.08326], [-0.13026, 1.14080, -0.01055], [-0.02400, -0.12897, 1.15297]]


def _ply_raw(src):
    """(header en bytes, arreglo estructurado con todas las propiedades) de un PLY binario de un elemento."""
    import numpy as np
    types = {"float": "<f4", "double": "<f8", "uchar": "u1", "int": "<i4"}
    with open(src, "rb") as f:
        header = b""
        while not header.rstrip().endswith(b"end_header"):
            line = f.readline()
            if not line:
                raise RuntimeError("PLY sin end_header: %s" % src)
            header += line
        props = [l.split()[1:] for l in header.decode("ascii").splitlines() if l.startswith("property")]
        return header, np.fromfile(f, dtype=[(n, types[t]) for t, n in props])


def to_world(P, R, s, T):
    """Del espacio de SHARP al mundo nivelado (Axis SHARP_mundo: SRT, rot_order ZXY)."""
    import numpy as np
    return (s * P) @ np.asarray(R).T + np.asarray(T)


def fit_box(W, cam_pos, k=3.0):
    """Caja (xmin, ymin, zmin, xmax, ymax, zmax) con los splats a menos de k veces la distancia mediana
    a la cámara: deja fuera lo que SHARP manda lejos (cielo, luces quemadas)."""
    import numpy as np
    d = np.linalg.norm(W - np.asarray(cam_pos), axis=1)
    Q = W[d < k * np.median(d)]
    return [round(float(v), 2) for v in np.r_[Q.min(0), Q.max(0)]]


def _write_ply(dst, header, a):
    """Escribe el PLY con el conteo del header al día; a medio escribir no queda con el nombre final."""
    header = re.sub(rb"element vertex \d+", b"element vertex %d" % len(a), header)
    with open(dst + ".tmp", "wb") as f:
        f.write(header)
        a.tofile(f)
    os.replace(dst + ".tmp", dst)


def crop_ply(src, dst, box, R, s, T):
    """Copia de src con solo los splats dentro de box (en el mundo del nodo): una caja (xmin, ymin, zmin, xmax,
    ymax, zmax) o una forma de FieldShape (dict, ver inside_shape). Devuelve (quedan, total)."""
    import numpy as np
    header, a = _ply_raw(src)
    W = to_world(np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64), R, s, T)
    keep = inside_shape(W, box) if isinstance(box, dict) else np.all((W >= box[:3]) & (W <= box[3:]), 1)
    if not keep.any():  # un PLY sin splats rompe el GeoReference ("Error translating PLY to USD")
        raise RuntimeError("La %s quedó vacía: no hay splats dentro." % ("forma" if isinstance(box, dict) else "caja"))
    _write_ply(dst, header, a[keep])
    return int(keep.sum()), len(a)


# --- formas de FieldShape -----------------------------------------------------------------------
# El test de "dentro" de las 8 formas de la FieldShape de Nuke 17 viene de DBS_SplatTrain (David Borrull, MIT),
# que lo verificó píxel a píxel contra GeoDeletePoints: un splat está dentro si su centro lo está.

def shape_matrix(text):
    """Tcl 'value FieldShape1.knob.matrix' (su transformación completa en el cuadro actual, por filas:
    '{1 0 0 tx} {0 1 0 ty} ...') -> 16 valores por filas."""
    v = [float(x) for x in text.replace("{", " ").replace("}", " ").split()]
    if len(v) != 16:
        raise ValueError("no es una matriz 4x4: %r" % text)
    return v


def inside_shape(W, shape):
    """Máscara de los puntos W (N x 3, en el mundo) dentro de la forma. shape = {'shape', 'matrix' (16 valores por
    filas) y los parámetros de la FieldShape: radius, height, top_radius, minor_radius, bounds, point_a, point_b}.
    En su espacio: sphere (radio), ellipsoid y box (bounds), cylinder y cone (a lo largo de Y, centrados), torus
    (anillo radius, tubo minor_radius, alrededor de Y), line_segment (cápsula de a a b) y plane (y <= 0)."""
    import numpy as np
    try:
        M = np.linalg.inv(np.asarray(shape["matrix"], float).reshape(4, 4))
    except np.linalg.LinAlgError:
        raise ValueError("la transformación de la forma es plana (escala 0)")
    L = W @ M[:3, :3].T + M[:3, 3]
    x, y, z = L.T
    kind, r, h = shape["shape"], float(shape.get("radius", 0.5)), float(shape.get("height", 1.0))
    if kind == "sphere":
        return x * x + y * y + z * z <= r * r
    if kind in ("box", "ellipsoid"):
        b = np.asarray(shape.get("bounds", (-0.5, -0.5, -0.5, 0.5, 0.5, 0.5)), float)
        if kind == "box":
            return np.all((L >= b[:3]) & (L <= b[3:]), 1)
        c, ax = (b[:3] + b[3:]) / 2, np.maximum(np.abs(b[3:] - b[:3]) / 2, 1e-9)
        return (((L - c) / ax) ** 2).sum(1) <= 1.0
    if kind in ("cylinder", "cone"):
        top = float(shape.get("top_radius", 0.3)) if kind == "cone" else r
        rad = r + (top - r) * (y + h / 2) / h if h else np.full(len(y), r)
        return (np.abs(y) <= h / 2) & (x * x + z * z <= rad * rad)
    if kind == "torus":
        return (np.hypot(x, z) - r) ** 2 + y * y <= float(shape.get("minor_radius", 0.3)) ** 2
    if kind == "line_segment":
        a, d = np.asarray(shape.get("point_a", (0, 0, 0)), float), np.asarray(shape.get("point_b", (0, 1, 0)), float)
        d = d - a
        t = np.clip((L - a) @ d / max(float(d @ d), 1e-20), 0, 1)
        return ((L - a - t[:, None] * d) ** 2).sum(1) <= r * r
    if kind == "plane":
        return y <= 0.0
    raise ValueError("forma desconocida: %s" % kind)


def matte_ply(src, dst, shape, R, s, T):
    """Copia de src para un matte (idea de DBS_SplatMatte): los splats dentro de la forma en blanco y el resto en negro
    opaco, con su posición, tamaño y opacidad. Renderizada por la cámara da el matte de lo que la forma encierra,
    con la oclusión de la escena y bordes suaves. Devuelve (dentro, total)."""
    import numpy as np
    header, a = _ply_raw(src)
    inside = inside_shape(to_world(np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64), R, s, T), shape)
    v = np.where(inside, 0.5, -0.5) / SH_C0  # color = 0.5 + SH_C0 * f_dc: 1 dentro, 0 fuera
    for n in a.dtype.names:
        if n.startswith("f_dc_"):
            a[n] = v
        elif n.startswith("f_rest_"):
            a[n] = 0.0  # sin brillo que cambie con la vista
    _write_ply(dst, header, a)
    return int(inside.sum()), len(a)


def decimate_ply(src, dst, keep):
    """Copia liviana con los keep splats más visibles: opacidad x área de los dos ejes mayores (criterio de
    DBS_SplatTrain). Mantiene el orden del archivo. Devuelve (quedan, total)."""
    import numpy as np
    header, a = _ply_raw(src)
    if keep >= len(a):
        raise RuntimeError("tiene %d splats: un proxy de %d no sería más liviano" % (len(a), keep))
    sc = np.stack([a["scale_%d" % i] for i in range(3)], 1).astype(np.float64)
    score = np.exp(np.minimum(sc.sum(1) - sc.min(1), 80.0)) / (1.0 + np.exp(-np.clip(a["opacity"].astype(np.float64), -60, 60)))
    _write_ply(dst, header, a[np.sort(np.argpartition(-score, keep)[:keep])])
    return keep, len(a)


# --- cámaras Nuke <-> COLMAP --------------------------------------------------------------------
# Nuke: cámara -> mundo, mira hacia -Z con Y arriba. COLMAP: mundo -> cámara, mira hacia +Z con Y abajo.

FLIP_YZ = ((1, 0, 0), (0, -1, 0), (0, 0, -1))


def nuke_to_colmap(R, C):
    """Giro R (cámara -> mundo) y posición C de una cámara de Nuke -> (qw, qx, qy, qz, tx, ty, tz) de COLMAP."""
    import numpy as np
    Rw = (np.asarray(R, float) @ np.array(FLIP_YZ, float)).T  # mundo -> cámara
    return list(_quat(Rw)) + list(-Rw @ np.asarray(C, float))


def colmap_to_nuke(qt):
    """(qw, qx, qy, qz, tx, ty, tz) de COLMAP -> (R cámara -> mundo, posición) de Nuke."""
    import numpy as np
    w, x, y, z = np.asarray(qt[:4], float) / np.linalg.norm(qt[:4])
    Rw = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                   [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                   [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])
    return Rw.T @ np.array(FLIP_YZ, float), -Rw.T @ np.asarray(qt[4:], float)


def _quat(R):
    """Matriz de rotación -> cuaternión (w, x, y, z), estable también con giros cercanos a 180°."""
    import numpy as np
    K = np.array([[R[0, 0] - R[1, 1] - R[2, 2], 0, 0, 0],
                  [R[0, 1] + R[1, 0], R[1, 1] - R[0, 0] - R[2, 2], 0, 0],
                  [R[0, 2] + R[2, 0], R[1, 2] + R[2, 1], R[2, 2] - R[0, 0] - R[1, 1], 0],
                  [R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1], R[0, 0] + R[1, 1] + R[2, 2]]]) / 3.0
    w, v = np.linalg.eigh(K, UPLO="L")
    x, y, z, qw = v[:, np.argmax(w)]
    return np.array([qw, x, y, z]) * (1 if qw >= 0 else -1)


def merge_plys(items, dst, cams=None, tol=0.0):
    """Un solo PLY con los splats de varios, cada uno llevado a su mundo. items = [(ply, R, escala, T), ...].
    Además de la posición, cada splat lleva su tamaño (log, + ln escala) y su giro (cuaternión w, x, y, z).
    Con cams = [(f_px, (W, H)), ...] (la cámara de SHARP de cada uno) y tol > 0, quita los repetidos donde
    se superponen (overlap_keep). Devuelve (quedaron, quitados)."""
    import numpy as np
    header, raw = None, []
    for src, R, s, T in items:
        h, a = _ply_raw(src)
        if raw and a.dtype != raw[0].dtype:
            raise RuntimeError("Los PLY no tienen las mismas propiedades: %s" % os.path.basename(src))
        header = header or h
        raw.append(a)
    Ps = [np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64) for a in raw]
    keep = overlap_keep(Ps, [it[1:] for it in items], cams, tol) if cams and tol > 0 else [None] * len(raw)
    parts = []
    for (src, R, s, T), a, P, k in zip(items, raw, Ps, keep):
        a, P = (a, P) if k is None else (a[k], P[k])
        a = a.copy()
        P = to_world(P, R, s, T)
        a["x"], a["y"], a["z"] = P[:, 0], P[:, 1], P[:, 2]
        for k in ("scale_0", "scale_1", "scale_2"):
            a[k] += np.log(s)
        w0, x0, y0, z0 = _quat(np.asarray(R, float))
        w1, x1, y1, z1 = (a["rot_%d" % i].astype(np.float64) for i in range(4))
        a["rot_0"] = w0 * w1 - x0 * x1 - y0 * y1 - z0 * z1
        a["rot_1"] = w0 * x1 + x0 * w1 + y0 * z1 - z0 * y1
        a["rot_2"] = w0 * y1 - x0 * z1 + y0 * w1 + z0 * x1
        a["rot_3"] = w0 * z1 + x0 * y1 - y0 * x1 + z0 * w1
        parts.append(a)
    out = np.concatenate(parts)
    header = re.sub(rb"element vertex \d+", b"element vertex %d" % len(out), header)
    with open(dst + ".tmp", "wb") as f:
        f.write(header)
        out.tofile(f)
    os.replace(dst + ".tmp", dst)
    return len(out), sum(len(a) for a in raw) - len(out)


def preview_ply(src, acescg=True):
    """Copia del PLY con el color en Rec.709 de pantalla (gamma 2.4, recortado a 0-1), para ver los splats
    en el viewer 3D como en el monitor. Solo previs: el color deja de ser lineal. Se crea una vez por PLY."""
    import numpy as np
    dst = src[:-4] + "_rec709.ply"
    if os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
        return dst
    header, a = _ply_raw(src)
    lin = 0.5 + SH_C0 * np.stack([a["f_dc_%d" % i] for i in range(3)], 1).astype(np.float64)
    if acescg:
        lin = lin @ np.array(ACESCG_TO_REC709).T
    disp = np.clip(lin, 0, 1) ** (1 / 2.4)
    for i in range(3):
        a["f_dc_%d" % i] = (disp[:, i] - 0.5) / SH_C0
    with open(dst, "wb") as f:
        f.write(header)
        a.tofile(f)
    return dst


def _ransac_plane(Q, tol, accept=None, iters=1500, seed=0, max_samples=50000, weights=None):
    """Plano dominante de Q (N x 3): RANSAC + ajuste por SVD de los inliers. tol(X) = tolerancia por punto.
    accept(n, a) filtra candidatos (normal, punto del plano); weights = peso de cada punto en el puntaje
    (por defecto todos 1). Devuelve (normal, centroide de los inliers) o None."""
    import numpy as np
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(Q), min(len(Q), max_samples), replace=False)
    S = Q[pick]
    tol_s = tol(S)
    w_s = np.ones(len(S)) if weights is None else np.asarray(weights)[pick]
    best, plane = 0, None
    for _ in range(iters):
        a, b, c = S[rng.choice(len(S), 3, replace=False)]
        n = np.cross(b - a, c - a)
        length = np.linalg.norm(n)
        if length < 1e-9:
            continue
        n = n / length
        if accept and not accept(n, a):
            continue
        k = float(w_s[np.abs((S - a) @ n) < tol_s].sum())
        if k > best:
            best, plane = k, (n, a)
    if plane is None:
        return None
    n, a = plane
    inl = Q[np.abs((Q - a) @ n) < tol(Q)]
    c = inl.mean(0)
    return np.linalg.svd(inl - c, full_matrices=False)[2][2], c


def floor_orient(P, opacity):
    """Piso por RANSAC en los splats bajo la cámara.
    Devuelve (rx, rz, altura) de un Axis ZXY/SRT que deja ese piso en Y=0, con el origen bajo la cámara."""
    import numpy as np
    d = -P[:, 2]
    # shortcut: busca el piso bajo la cámara (Y < -0.5); en planos cenitales no hay piso así y falla
    Q = P[(opacity > 0) & (P[:, 1] < -0.5) & (d > 0) & (d < 40)]  # opacity > 0 = alpha > 0.5
    plane = _ransac_plane(Q, lambda X: 0.02 * np.maximum(-X[:, 2], 1),  # el error de depth crece con la distancia
                          accept=lambda n, a: abs(n[1]) >= 0.85) if len(Q) >= 100 else None  # casi horizontal (< 32°)
    if plane is None:
        raise RuntimeError("No encontré piso bajo la cámara.")
    n, c = plane
    n = n if n[1] >= 0 else -n
    rz = np.arctan2(n[0], n[1])                  # Rz lleva la normal al plano YZ...
    rx = -np.arctan2(n[2], np.hypot(n[0], n[1]))  # ...y Rx la deja en +Y
    return float(np.degrees(rx)), float(np.degrees(rz)), float(-(n @ c))


# --- matchmove --------------------------------------------------------------------------------

def cam_pose(world_matrix):
    """world_matrix de Nuke (16 valores, por filas) -> (R sin escala, posición) de la cámara en el mundo."""
    import numpy as np
    M = np.array(world_matrix, float).reshape(4, 4)
    return M[:3, :3] / np.linalg.norm(M[:3, :3], axis=0), M[:3, 3].copy()


def _project(Q, f_px, size):
    """Puntos en el espacio de una cámara de SHARP (mira hacia -Z) -> (u, v, z, adentro): píxel, distancia
    hacia -Z y si caen delante de la cámara y dentro del cuadro."""
    import numpy as np
    W, H = size
    z = -Q[:, 2]
    front = z > 1e-6
    zs = np.where(front, z, 1.0)
    u, v = W / 2.0 + f_px * Q[:, 0] / zs, H / 2.0 + f_px * Q[:, 1] / zs
    return u, v, z, front & (u >= 0) & (u < W) & (v >= 0) & (v < H)


def _depth_map(u, v, z, size, cell=8):
    """Profundidad de la capa visible por celda de cell px (percentil 25 de z, para quedarse con la de adelante).
    u, v dentro del cuadro. Devuelve una función (u, v) -> profundidad, NaN donde la celda está vacía."""
    import numpy as np
    W, H = size
    gw = int(W // cell) + 1
    ci = (np.asarray(v) // cell).astype(int) * gw + (np.asarray(u) // cell).astype(int)
    order = np.lexsort((z, ci))
    cells, start, count = np.unique(ci[order], return_index=True, return_counts=True)
    dmap = np.full(gw * (int(H // cell) + 1), np.nan)
    dmap[cells] = np.asarray(z)[order][start + (count - 1) // 4]
    return lambda pu, pv: dmap[(np.asarray(pv) // cell).astype(int) * gw + (np.asarray(pu) // cell).astype(int)]


def overlap_keep(Ps, poses, cams, tol):
    """Qué splats quedan al juntar: cada uno completa lo que los demás no ven, sin repetir superficies.
    Ps: posiciones de cada PLY en el espacio de su cámara de SHARP; poses: (R, s, T) de ese espacio al mundo;
    cams: (f_px, (W, H)). Un splat sale cuando otra cámara ve esa zona y:
    - está escondido en su propia cámara (una capa que SHARP inventó detrás de algo) y la otra cámara ve hasta
      ahí o más allá; o
    - es de la capa visible, la otra cámara ve la misma superficie (su capa visible a menos de tol de
      profundidad relativa) y la ve mejor (menos metros por píxel: distancia / focal).
    Lo que la otra cámara no ve (fuera del cuadro o tapado para ella) queda.
    shortcut: lo que ninguna cámara ve de frente queda repetido (cada una lo inventa); si molesta, recortar."""
    import numpy as np
    depth = []
    for P, (f, size) in zip(Ps, cams):
        u, v, z, ok = _project(P, f, size)
        depth.append(_depth_map(u[ok], v[ok], z[ok], size))
    keep = []
    for i, (P, (R, s, T), (f, size)) in enumerate(zip(Ps, poses, cams)):
        u, v, z, ok = _project(P, f, size)
        hidden = np.zeros(len(P), bool)
        hidden[ok] = z[ok] > depth[i](u[ok], v[ok]) * (1 + tol)  # celda vacía (NaN) = no escondido
        fp = s * np.linalg.norm(P, axis=1) / f
        X = to_world(P, R, s, T)
        drop = np.zeros(len(P), bool)
        for j, ((Rj, sj, Tj), (fj, size_j)) in enumerate(zip(poses, cams)):
            if j == i:
                continue
            Q = (X - np.asarray(Tj)) @ np.asarray(Rj) / sj  # mundo -> espacio de la cámara j
            uj, vj, zj, okj = _project(Q, fj, size_j)
            rel = np.full(len(P), np.nan)
            rel[okj] = zj[okj] / depth[j](uj[okj], vj[okj])  # 1 = sobre la capa visible de j; < 1 = delante
            fpj = sj * np.linalg.norm(Q, axis=1) / fj
            better = (fpj < fp) | ((fpj == fp) & (j < i))  # empate (la misma vista dos veces): queda el primero
            with np.errstate(invalid="ignore"):
                drop |= (hidden & (rel < 1 + tol)) | (~hidden & (np.abs(rel - 1) < tol) & better)
        keep.append(~drop)
    return keep


def scale_from_points(u, v, z, Pw, R, T, f_px, size, cell=8):
    """Escala SHARP -> track: mediana en log de z_track / z_SHARP en los puntos del track que caen sobre la imagen.
    u, v, z: splats vistos por la cámara de SHARP (z = distancia hacia -Z). Pw: puntos del track en el mundo.
    R, T: pose de la cámara del track en el cuadro generado. La profundidad de SHARP por celda es el percentil 25,
    para quedarse con la capa visible. Devuelve (escala, dispersión MAD en log, puntos usados)."""
    import numpy as np
    lr = track_ratios(u, v, z, Pw, R, T, f_px, size, cell)[2]
    if len(lr) < 20:
        raise RuntimeError("solo %d puntos del track caen sobre el cuadro (hacen falta 20)" % len(lr))
    med = np.median(lr)
    return float(np.exp(med)), float(np.median(np.abs(lr - med))), len(lr)


def track_ratios(u, v, z, Pw, R, T, f_px, size, cell=8):
    """Los puntos del track que caen sobre la imagen y tienen splats debajo: (u, v, log(z_track / z_SHARP)).
    Mismos argumentos que scale_from_points."""
    import numpy as np
    depth = _depth_map(u, v, z, size, cell)
    pu, pv, zt, inside = _project((np.asarray(Pw, float).reshape(-1, 3) - T) @ R, f_px, size)  # mundo -> cámara: R^T (p - T)
    pu, pv, zt = pu[inside], pv[inside], zt[inside]
    zs = depth(pu, pv)
    good = np.isfinite(zs) & (zs > 0)
    return pu[good], pv[good], np.log(zt[good] / zs[good])


def depth_field(pu, pv, lr, size, sigma=0.12, step=32, prior=3.0):
    """Corrección suave de la profundidad de SHARP sobre la imagen, desde los log-cocientes track/SHARP de los
    puntos (track_ratios), relativa a su mediana (la escala global ya la pone el mundo). Regresión gaussiana de
    ancho sigma·W, en 3 pasadas que dejan fuera los puntos a más de 3 MAD; donde hay pocos puntos (menos peso que
    'prior'), tiende a no corregir. Devuelve una función (u, v) -> log del factor."""
    import numpy as np
    W, H = size
    gx, gy = np.arange(0, W + step, step, dtype=float), np.arange(0, H + step, step, dtype=float)
    r, sd = lr - np.median(lr), sigma * W
    Kx = np.exp(-0.5 * ((gx[:, None] - pu[None]) / sd) ** 2)
    Ky = np.exp(-0.5 * ((gy[:, None] - pv[None]) / sd) ** 2)

    def sampler(field):
        def at(u, v):
            fx = np.clip(np.asarray(u, float) / step, 0, len(gx) - 1.001)
            fy = np.clip(np.asarray(v, float) / step, 0, len(gy) - 1.001)
            x0, y0 = fx.astype(int), fy.astype(int)
            ax, ay = fx - x0, fy - y0
            return ((1 - ay) * ((1 - ax) * field[y0, x0] + ax * field[y0, x0 + 1])
                    + ay * ((1 - ax) * field[y0 + 1, x0] + ax * field[y0 + 1, x0 + 1]))
        return at

    w = np.ones(len(r))
    for _ in range(3):
        field = ((Ky * (w * r)) @ Kx.T) / ((Ky * w) @ Kx.T + prior)
        res = r - sampler(field)(pu, pv)
        w = (np.abs(res) < 3 * 1.4826 * np.median(np.abs(res))).astype(float)
    return sampler(field)


def splat_normals(P, f_px, size, cell=None, radius=3, edge=0.04):
    """Normales (espacio de SHARP, hacia la cámara) desde la superficie visible de la cámara de SHARP: mapa de
    profundidad por celdas, derivadas de un solo lado (las que no cruzan un borde de profundidad) y un promedio de
    radio 'radius' celdas que no mezcla superficies a más de 'edge' de profundidad relativa. Los ejes de las
    gaussianas no sirven: en SHARP el más corto apunta casi siempre a la cámara (medido).
    shortcut: los splats escondidos toman la normal de lo visible delante; si en un relight se nota, darles su propio mapa."""
    import numpy as np
    W, H = size
    cell = cell or max(2, int(round(W / 480.0)))  # ~480 celdas de ancho (8 px en UHD)
    u, v, z, ok = _project(P, f_px, size)
    depth = _depth_map(u[ok], v[ok], z[ok], size, cell)
    gx, gy = np.meshgrid(np.arange(cell / 2.0, W, cell), np.arange(cell / 2.0, H, cell))
    Z = depth(gx.ravel(), gy.ravel()).reshape(gx.shape)
    X = np.stack([(gx - W / 2.0) / f_px * Z, (gy - H / 2.0) / f_px * Z, -Z], -1)

    def deriv(axis):  # de las dos diferencias, la de menor salto de profundidad (no cruza bordes)
        Xp = np.pad(X, [(1, 1) if a == axis else (0, 0) for a in range(2)] + [(0, 0)], mode="edge")
        sl = lambda a, b: tuple(slice(a, b) if i == axis else slice(None) for i in range(2))  # noqa: E731
        fwd, bwd = Xp[sl(2, None)] - X, X - Xp[sl(None, -2)]
        pick = np.abs(fwd[..., 2]) <= np.abs(bwd[..., 2])
        d = np.where(pick[..., None], fwd, bwd)
        return np.where(np.isfinite(d), d, np.where(np.isfinite(fwd), fwd, bwd))

    N = np.cross(deriv(1), deriv(0))
    N *= np.where((N * X).sum(-1) > 0, -1, 1)[..., None]  # hacia la cámara (X apunta desde la cámara)
    acc, Zs = np.zeros_like(N), np.nan_to_num(Z, nan=-1.0)
    Np = np.pad(np.nan_to_num(N), ((radius, radius), (radius, radius), (0, 0)))
    Zp = np.pad(Zs, radius, constant_values=-1.0)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            nb = Zp[radius + dy:radius + dy + Z.shape[0], radius + dx:radius + dx + Z.shape[1]]
            same = (nb > 0) & (np.abs(nb / np.where(Zs > 0, Zs, 1.0) - 1) < edge)
            acc += same[..., None] * Np[radius + dy:radius + dy + Z.shape[0], radius + dx:radius + dx + Z.shape[1]]
    n = np.linalg.norm(acc, axis=-1, keepdims=True)
    Nm = np.where(n > 1e-9, acc / np.maximum(n, 1e-9), np.nan)
    iy = np.clip((v // cell).astype(int), 0, Z.shape[0] - 1)
    ix = np.clip((u // cell).astype(int), 0, Z.shape[1] - 1)
    out = Nm[iy, ix]
    toward = -P / np.maximum(np.linalg.norm(P, axis=1, keepdims=True), 1e-9)
    bad = ~np.isfinite(out).all(1) | (P[:, 2] >= 0)
    out[bad] = toward[bad]  # sin superficie debajo: de frente a la cámara
    return out.astype(np.float32)


def add_normals(src, dst, f_px, size):
    """Copia de src con nx, ny, nz (splat_normals): GeoReference los pasa al atributo 'normals' del splat, y con
    eso SplatRender puede iluminarlo (relight). Devuelve dst."""
    import numpy as np
    header, a = _ply_raw(src)
    P = np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64)
    N = splat_normals(P, f_px, size)
    names = [n for n in a.dtype.names if n not in ("nx", "ny", "nz")]
    b = np.zeros(len(a), [(n, a.dtype[n]) for n in names] + [(k, "<f4") for k in ("nx", "ny", "nz")])
    for n in names:
        b[n] = a[n]
    b["nx"], b["ny"], b["nz"] = N.T
    lines = [l for l in header.decode("ascii").splitlines() if not re.match(r"property \w+ n[xyz]$", l)]
    end = lines.index("end_header")
    header = "\n".join(lines[:end] + ["property float nx", "property float ny", "property float nz"] + lines[end:]) + "\n"
    with open(dst + ".tmp", "wb") as f:
        f.write(header.encode("ascii"))
        b.tofile(f)
    os.replace(dst + ".tmp", dst)
    return dst


def correct_ply(src, dst, field, f_px, size):
    """Copia de src con cada splat movido a lo largo de su rayo por exp(field(u, v)) (y su tamaño igual): desde la
    cámara de SHARP la imagen no cambia; cambia la profundidad. Devuelve el factor mínimo y máximo aplicados."""
    import numpy as np
    header, a = _ply_raw(src)
    P = np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64)
    u, v = _project(P, f_px, size)[:2]  # los de detrás de la cámara o fuera del cuadro toman el borde del campo
    c = np.where(P[:, 2] < 0, field(u, v), 0.0)
    for k, x in zip("xyz", P.T):
        a[k] = x * np.exp(c)
    for k in ("scale_0", "scale_1", "scale_2"):
        a[k] += c
    with open(dst + ".tmp", "wb") as f:
        f.write(header)
        a.tofile(f)
    os.replace(dst + ".tmp", dst)
    return float(np.exp(c.min())), float(np.exp(c.max()))


def floor_scale(R, T, floor):
    """Escala SHARP -> track con un track que tiene el piso en Y=0: altura de la cámara del track sobre ese piso
    dividida por la altura de la cámara de SHARP sobre el suyo. Devuelve (escala, grados entre el piso de SHARP
    llevado al mundo del track y el horizontal), el segundo como control."""
    import numpy as np
    rx, rz, h = floor
    if T[1] <= 0:
        raise RuntimeError("la cámara del track está bajo Y=0: el track no tiene el piso en Y=0")
    up = R @ (rot_zxy(rx, 0, rz).T @ np.array([0.0, 1.0, 0.0]))  # normal del piso de SHARP en el mundo del track
    return float(T[1] / h), float(np.degrees(np.arccos(np.clip(up[1], -1, 1))))


# --- cards ------------------------------------------------------------------------------------

def rot_zxy(rx, ry, rz):
    """Matriz de rotación de Nuke con rot_order ZXY (grados): R = Ry · Rx · Rz (medido en Nuke 17.1)."""
    import numpy as np
    a, b, c = np.radians([rx, ry, rz])
    Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    Ry = np.array([[np.cos(b), 0, np.sin(b)], [0, 1, 0], [-np.sin(b), 0, np.cos(b)]])
    Rz = np.array([[np.cos(c), -np.sin(c), 0], [np.sin(c), np.cos(c), 0], [0, 0, 1]])
    return Ry @ Rx @ Rz


def euler_zxy(R):
    """Inversa de rot_zxy: (rx, ry, rz) en grados."""
    import numpy as np
    rx = np.arcsin(np.clip(-R[1, 2], -1, 1))
    return tuple(float(v) for v in np.degrees([rx, np.arctan2(R[0, 2], R[2, 2]), np.arctan2(R[1, 0], R[1, 1])]))


def card_at_point(P, cam_pos, cam_R, f_px, size, pick, spin=0.0, radius_px=120.0, upright=True):
    """Card pegada a la superficie bajo el píxel pick (Nuke: origen abajo a la izquierda).
    P = posiciones (mundo) de lo que se ve alrededor del punto. Ajusta un plano a P, pone el centro donde
    el rayo del punto corta ese plano y orienta la card con la superficie: en paredes, el borde de abajo
    queda horizontal en el mundo; en pisos y techos, alineado con la cámara. spin gira en el plano (grados).
    Devuelve translate, rotate (ZXY), distancia a la cámara y la fracción de P en el plano."""
    import numpy as np
    if len(P) < 20:
        raise RuntimeError("Hay muy poca superficie bajo el punto.")
    cam_pos, cam_R = np.asarray(cam_pos, float), np.asarray(cam_R, float)
    W, H = size
    d = cam_R @ np.array([(pick[0] - W / 2.0) / f_px, (pick[1] - H / 2.0) / f_px, -1.0])
    dn = d / np.linalg.norm(d)
    # 1) mapa de profundidad de la capa visible: ventanas en grilla dentro del radio; en cada una, el
    #    percentil 25 de la distancia de sus splats. Los splats sueltos forman estelas a lo largo del rayo
    #    (ruido de SHARP ~2 %) y con ellos los planos de canto ganaban; la capa visible no tiene ese problema.
    V = P - cam_pos
    rng_ = np.linalg.norm(V, axis=1)
    loc = V @ cam_R  # coordenadas de cámara
    u = W / 2.0 + f_px * loc[:, 0] / -loc[:, 2]
    v = H / 2.0 + f_px * loc[:, 1] / -loc[:, 2]
    step = radius_px / 4.0
    pts, wts, px_d = [], [], []
    for gy in np.arange(-4, 5):
        for gx in np.arange(-4, 5):
            cx, cy = pick[0] + gx * step, pick[1] + gy * step
            dd = np.hypot(cx - pick[0], cy - pick[1])
            if dd > radius_px:
                continue
            m = (np.abs(u - cx) < 0.6 * step) & (np.abs(v - cy) < 0.6 * step)
            if m.sum() < 5:
                continue
            idx = np.flatnonzero(m)
            pts.append(P[idx[np.argsort(rng_[idx])[(len(idx) - 1) // 4]]])  # el splat real del percentil 25
            px_d.append(dd)
    if len(pts) < 6:
        raise RuntimeError("Hay muy poca superficie bajo el punto.")
    pts, px_d = np.array(pts), np.array(px_d)
    Vp = pts - cam_pos
    tp = np.linalg.norm(Vp, axis=1)
    rays = Vp / tp[:, None]
    wts = np.exp(-0.5 * (px_d / (0.5 * radius_px)) ** 2)  # más peso cerca del punto
    front = pts[np.argmin(px_d)]
    front_t = np.linalg.norm(front - cam_pos)
    # 2) plano: error medido a lo largo del rayo (ahí está el ruido); pasa por la superficie bajo el punto
    #    y no se ve de canto (> ~3,5° respecto del rayo). RANSAC chico + ajuste en profundidad inversa.
    k = 0.01  # ruido de la capa visible; con 2-3 % el letrero volvía a quedar oblicuo (medido)

    def ray_err(n, a, X=pts, R_=rays):
        return np.abs((X - a) @ n) / np.maximum(np.abs(R_ @ n), 1e-3)

    ok = lambda n, a: ray_err(n, a, front[None], dn[None])[0] < 2 * k * front_t and abs(n @ dn) > 0.06
    rng = np.random.default_rng(0)
    best, plane = 0.0, None
    for _ in range(300):
        p0, p1, p2 = pts[rng.choice(len(pts), 3, replace=False)]
        n = np.cross(p1 - p0, p2 - p0)
        if np.linalg.norm(n) < 1e-9:
            continue
        n = n / np.linalg.norm(n)
        if not ok(n, p0):
            continue
        score = float(wts[ray_err(n, p0) < k * tp].sum())
        if score > best:
            best, plane = score, (n, p0)
    if plane is None:
        raise RuntimeError("No hay una superficie clara bajo el punto: muévelo o cambia el radio.")
    inl = ray_err(*plane) < k * tp
    if inl.sum() >= 3:
        # para un plano n·(p - cam) = d0: 1/t = (n/d0)·r̂, lineal en n/d0
        sw = np.sqrt(wts[inl])
        av = np.linalg.lstsq(rays[inl] * sw[:, None], sw / tp[inl], rcond=None)[0]
        n, c = av / np.linalg.norm(av), cam_pos + av / np.dot(av, av)
        if abs(n @ dn) <= 0.06 or not ok(n, c):
            n, c = plane  # el ajuste fino se fue de canto o se alejó del punto: queda el de RANSAC
    else:
        n, c = plane
    if upright:  # en el mundo nivelado: casi horizontal -> horizontal; si no, vertical (quita el cabeceo de ruido)
        up = np.array([0.0, 1.0, 0.0])
        n = up * np.sign(n @ up) if abs(n @ up) > 0.7 else (n - (n @ up) * up) / np.linalg.norm(n - (n @ up) * up)
        c = front
    n = n if n @ (cam_pos - c) > 0 else -n  # la cara mira a la cámara
    t = ((c - cam_pos) @ n) / (d @ n)
    if t <= 0:
        raise RuntimeError("El punto no apunta a la superficie.")
    up = np.array([0.0, 1.0, 0.0])
    x = np.cross(up, n) if abs(n @ up) < 0.95 else cam_R[:, 0] - (cam_R[:, 0] @ n) * n
    x /= np.linalg.norm(x)
    y = np.cross(n, x)
    a = np.radians(spin)
    x, y = np.cos(a) * x + np.sin(a) * y, -np.sin(a) * x + np.cos(a) * y
    fit = float(np.sum(wts * (ray_err(n, c) < k * tp)) / wts.sum())  # cerca del punto pesa más
    return dict(translate=(cam_pos + t * d).tolist(), rotate=euler_zxy(np.c_[x, y, n]),
                distance=float(t * np.linalg.norm(d)), fit=fit)
