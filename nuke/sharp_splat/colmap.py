"""Fotos de set en el mundo de un camera track, con COLMAP y sin mover las cámaras del track.

Adaptado de tools/DBS_add_photos.py de DBS_SplatTrain (David Borrull, MIT, https://github.com/dborrull/DBS_SplatTrain).
Pasos: SIFT de los cuadros con la cámara del track (pinhole, fija) y de las fotos (SIMPLE_RADIAL, focal inicial del
EXIF), todos los pares, puntos triangulados desde las cámaras fijas del track, fotos registradas con el track fijo
(la primera pasada encuentra el focal de las fotos; la segunda deja fijo el del track) y fotos sin distorsión."""

import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys

from . import core

PHOTO_EXT = (".jpg", ".jpeg", ".png", ".tif", ".tiff")
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def find():
    """colmap.exe: SHARP_SPLAT_COLMAP, el del PATH o el que instala AutoLens en .nuke."""
    cands = [os.environ.get("SHARP_SPLAT_COLMAP"), shutil.which("colmap"),
             os.path.expanduser("~/.nuke/AutoLens/.colmap_env/Library/bin/colmap.exe")]
    return next((c for c in cands if c and os.path.isfile(c)), None)


def _run(exe, log, *args):
    cmd = [exe] + [str(a) for a in args]
    log.write("\n$ %s\n" % subprocess.list2cmdline(cmd))
    log.flush()
    if subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW).returncode:
        raise RuntimeError("COLMAP %s falló (mira %s)" % (args[0], log.name))


def _lines(path):
    return [l.rstrip("\n") for l in open(path) if not l.startswith("#")]


def _images(model):
    """{nombre: ([qw qx qy qz tx ty tz], camera_id)} del images.txt de un modelo en texto."""
    return {s[9]: ([float(x) for x in s[1:8]], int(s[8]))
            for s in (l.split() for l in _lines(os.path.join(model, "images.txt"))[0::2]) if len(s) >= 10}


def _cameras(model):
    """{camera_id: (modelo, ancho, alto, [parámetros])} del cameras.txt."""
    return {int(s[0]): (s[1], int(s[2]), int(s[3]), [float(x) for x in s[4:]])
            for s in (l.split() for l in _lines(os.path.join(model, "cameras.txt"))) if s}


def _txt(exe, log, model, out):
    os.makedirs(out, exist_ok=True)
    _run(exe, log, "model_converter", "--input_path", model, "--output_path", out, "--output_type", "TXT")
    return out


def _gauge(frames, result):
    """COLMAP 4.2 deja la escena normalizada (escala y desplazamiento, sin giro) aunque fije las cámaras del track.
    Devuelve (s, d) con mundo de COLMAP = s * mundo del track + d, sacado de los centros del track, o falla si el track
    cambió de verdad (giros distintos, o centros que no calzan con una sola escala y desplazamiento)."""
    import numpy as np
    names = sorted(frames)
    if any(n not in result for n in names):
        raise RuntimeError("COLMAP dejó fuera cuadros del track: no se usa el resultado.")
    a = [core.colmap_to_nuke(frames[n]) for n in names]
    b = [core.colmap_to_nuke(result[n][0]) for n in names]
    if max(np.abs(Ra - Rb).max() for (Ra, _), (Rb, _) in zip(a, b)) > 1e-6:
        raise RuntimeError("COLMAP giró las cámaras del track: no se usa el resultado.")
    C0, C1 = np.array([c for _, c in a]), np.array([c for _, c in b])
    if np.ptp(C0, 0).max() < 1e-9:
        raise RuntimeError("la cámara del track no se mueve: COLMAP no puede triangular desde ella.")
    sol = np.linalg.lstsq(np.c_[C0.reshape(-1, 1), np.tile(np.eye(3), (len(names), 1))], C1.reshape(-1), rcond=None)[0]
    s, d = float(sol[0]), sol[1:]
    if s <= 0 or np.abs(C1 - (s * C0 + d)).max() > 1e-6 * np.ptp(C1, 0).max():
        raise RuntimeError("COLMAP movió las cámaras del track: no se usa el resultado.")
    return s, d


def _write(path, lines):
    with open(path, "w") as f:
        f.write("".join(l + "\n" for l in lines))
    return path


def place(exe, work, frames, size, f_px, photos, progress=None):
    """Coloca las fotos. work/images ya tiene los cuadros del plate, frames = {nombre: pose del track en COLMAP
    [qw qx qy qz tx ty tz]}, size = (ancho, alto) del plate, f_px = focal del track en píxeles.
    Devuelve ({foto: (ruta sin distorsión, pose COLMAP, [fx fy cx cy], (ancho, alto))}, puntos [(x, y, z)] en el
    mundo del track, fotos que no se pudieron colocar). Al terminar borra las copias de los cuadros y la base."""
    say = progress or (lambda frac, msg: None)
    img, db = os.path.join(work, "images"), os.path.join(work, "database.db")
    names = {"foto%02d_%s" % (i + 1, re.sub(r"[^\w.-]", "_", os.path.basename(p))): p for i, p in enumerate(photos)}
    for n, p in names.items():
        shutil.copy2(p, os.path.join(img, n))
    W, H = size
    params = [f_px, f_px, W / 2.0, H / 2.0]
    with open(os.path.join(work, "colmap.log"), "w") as log:
        say(0.05, "COLMAP: features de %d cuadros y %d fotos..." % (len(frames), len(names)))
        _run(exe, log, "feature_extractor", "--database_path", db, "--image_path", img,
             "--image_list_path", _write(os.path.join(work, "cuadros.txt"), sorted(frames)),
             "--ImageReader.camera_model", "PINHOLE", "--ImageReader.single_camera", 1,
             "--ImageReader.camera_params", ",".join(repr(p) for p in params))
        # una cámara por foto (DBS usa una para todas): las fotos pueden venir de otra cámara, con zoom o recortadas
        _run(exe, log, "feature_extractor", "--database_path", db, "--image_path", img,
             "--image_list_path", _write(os.path.join(work, "fotos.txt"), sorted(names)),
             "--ImageReader.camera_model", "SIMPLE_RADIAL", "--ImageReader.single_camera", 0)
        say(0.25, "COLMAP: comparando todos los pares...")
        _run(exe, log, "exhaustive_matcher", "--database_path", db)

        # el track como modelo de COLMAP con los ids de la base: una cámara, un rig, un frame por imagen
        con = sqlite3.connect(db)
        try:
            ids = {n: (i, c) for i, n, c in con.execute("select image_id, name, camera_id from images")}
            frame_of = dict((d, f) for f, d in con.execute("select frame_id, data_id from frame_data"))
            rig_of = dict(con.execute("select frame_id, rig_id from frames"))
            first = sorted(frames)[0]
            cam_id, rig_id = ids[first][1], rig_of[frame_of[ids[first][0]]]
            fixed = os.path.join(work, "track")
            os.makedirs(fixed)
            _write(os.path.join(fixed, "cameras.txt"), ["%d PINHOLE %d %d %s" % (cam_id, W, H, " ".join(map(repr, params)))])
            _write(os.path.join(fixed, "rigs.txt"), ["%d 1 CAMERA %d" % (rig_id, cam_id)])
            q = {n: " ".join(repr(float(v)) for v in frames[n]) for n in frames}
            _write(os.path.join(fixed, "images.txt"), ["%d %s %d %s\n" % (ids[n][0], q[n], cam_id, n) for n in sorted(frames)])
            _write(os.path.join(fixed, "frames.txt"), ["%d %d %s 1 CAMERA %d %d" % (frame_of[ids[n][0]], rig_id, q[n], cam_id, ids[n][0])
                                                       for n in sorted(frames)])
            _write(os.path.join(fixed, "points3D.txt"), [])
            tri, reg1, reg2 = (os.path.join(work, d) for d in ("tri", "reg1", "reg2"))
            for d in (tri, reg1, reg2):
                os.makedirs(d)
            say(0.5, "COLMAP: triangulando desde el track...")
            _run(exe, log, "point_triangulator", "--database_path", db, "--image_path", img, "--input_path", fixed,
                 "--output_path", tri, "--refine_intrinsics", 0, "--Mapper.ba_refine_focal_length", 0,
                 "--Mapper.ba_refine_extra_params", 0)
            common = ["--database_path", db, "--image_path", img, "--input_path", tri, "--Mapper.fix_existing_frames", 1,
                      "--Mapper.ba_refine_principal_point", 0, "--Mapper.multiple_models", 0]
            say(0.6, "COLMAP: colocando las fotos...")
            _run(exe, log, "mapper", *(common + ["--output_path", reg1]))  # encuentra el focal de las fotos
            reg1_txt = _txt(exe, log, reg1, os.path.join(work, "reg1_txt"))
            found, placed1 = _cameras(reg1_txt), [n for n in names if n in _images(reg1_txt)]
            if not placed1:
                raise RuntimeError("COLMAP no pudo colocar ninguna foto: comparten muy poco con los cuadros del plano.")
            for n in placed1:  # el lente que encontró queda como dato para la segunda pasada
                p = found[ids[n][1]][3]
                con.execute("update cameras set params=?, prior_focal_length=1 where camera_id=?",
                            (struct.pack("<%dd" % len(p), *p), ids[n][1]))
            con.commit()
        finally:
            con.close()
        say(0.75, "COLMAP: segunda pasada con el lente del track fijo...")
        _run(exe, log, "mapper", *(common + ["--output_path", reg2, "--Mapper.ba_refine_focal_length", 0,
                                             "--Mapper.ba_refine_extra_params", 0]))
        reg2_txt = _txt(exe, log, reg2, os.path.join(work, "reg2_txt"))
        result = _images(reg2_txt)
        s, d = _gauge(frames, result)
        if max(abs(x - y) for x, y in zip(_cameras(reg2_txt)[cam_id][3], params)) > 1e-6:
            raise RuntimeError("COLMAP cambió el lente del track: no se usa el resultado.")
        placed = sorted(n for n in names if n in result)
        say(0.85, "COLMAP: quitando la distorsión de %d fotos..." % len(placed))
        und = os.path.join(work, "sin_distorsion")
        _run(exe, log, "image_undistorter", "--image_path", img, "--input_path", reg2, "--output_path", und,
             "--output_type", "COLMAP", "--image_list_path", _write(os.path.join(work, "colocadas.txt"), placed))
        und_txt = _txt(exe, log, os.path.join(und, "sparse"), os.path.join(work, "sin_distorsion_txt"))
    cams, poses = _cameras(und_txt), _images(und_txt)
    out = {}
    for n in placed:
        qt, cid = poses.get(n, result[n])
        R, C = core.colmap_to_nuke(qt)
        _, w, h, p = cams[cid]
        out[names[n]] = (os.path.join(und, "images", n).replace("\\", "/"), core.nuke_to_colmap(R, (C - d) / s), p, (w, h))
    points = [[(float(v) - d[i]) / s for i, v in enumerate(r[1:4])]
              for r in (l.split() for l in _lines(os.path.join(reg2_txt, "points3D.txt"))) if r]
    shutil.rmtree(img, ignore_errors=True)  # copias de los cuadros y de las fotos: cientos de MB
    for f in (db, db + "-wal", db + "-shm"):
        if os.path.isfile(f):
            os.remove(f)
    return out, points, [names[n] for n in sorted(names) if n not in result]
