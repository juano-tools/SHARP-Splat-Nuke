"""Flujo completo del nodo en Nuke 17 sin ventana (usa ComfyUI y la GPU):

    Nuke17.1.exe -i -t --nukex tests/nuke_node_test.py <plate.####.exr> <primer cuadro> <focal> <carpeta temporal>

Hace a mano lo que hace el botón Generar (sin hilos: en -t no hay bucle de eventos).
"""

import os
import re
import sys
import time

import nuke

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "nuke"))
from sharp_splat import core, node  # noqa: E402
assert set(node.PARAMS) == {n for n, _ in core.SETTINGS}, "cada ajuste de SHARP necesita nombre y descripción"

plate, first, focal, tmp = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
nuke.root()["colorManagement"].setValue("OCIO")
read = nuke.nodes.Read(file=plate, first=first, last=first)
nuke.root()["first_frame"].setValue(first)
nuke.root()["last_frame"].setValue(first)
nuke.frame(first)
nuke.scriptSaveAs(os.path.join(tmp, "sharp_test.nk").replace("\\", "/"), overwrite=1)  # el EXR va junto al script

read.setSelected(True)
g = node.create()
assert g.input(0) is read and g.inputs() >= 1, "plate tiene que ser la entrada 0"

# un plate con overscan (como el de un undistort) se exporta recortado al formato: si no, SHARP ve un cuadro más ancho
import struct  # noqa: E402
adj = nuke.nodes.AdjBBox(numpixels=64)
adj.setInput(0, read)
hdr = open(node._export_frame(adj, first, node._job_dir(g, first)), "rb").read(4000)
win = [struct.unpack("<iiii", hdr[hdr.find(k) + len(k) + 11:hdr.find(k) + len(k) + 27]) for k in (b"dataWindow", b"displayWindow")]
assert win[0] == win[1], ("el EXR exportado no tiene que traer overscan", win)
nuke.delete(adj)
print("RESULT meta:", g["sharp_meta"].value(), "| focal", g["sharp_focal"].value(), "filmback", g["sharp_filmback"].value())
if not g["sharp_focal"].value():
    g["sharp_focal"].setValue(focal)

# lo mismo que generate(), sin hilo
fb = g["sharp_filmback"].value()
opts = {n: (bool if isinstance(d, bool) else type(d))(g["sharp_" + n].value()) for n, d in core.SETTINGS}
t0 = time.time()
exr = node._export_frame(read, first, node._job_dir(g, first))
paths = core.generate(exr, False, core.equiv_focal(focal, fb, read.width(), read.height()), fb,
                      "sharp_%s_f%04d_v001" % (g.name(), first), nuke.root()["workingSpaceLUT"].value(), opts)
print("RESULT SHARP %.1f s" % (time.time() - t0))
node._build(g, paths["nk"], dict(version=1, frame=first, exr=exr, ply=paths["ply"], status="v001"))
print("RESULT status:", g["sharp_status"].value())
assert "cámara a" in g["sharp_status"].value(), "tenía que nivelar el piso"

pts = [(1920, 1080), (600, 700), (3000, 400), (1000, 1800)]
px = lambda n: [round(n.sample("rgba.red", x, y), 5) for x, y in pts]
ref = px(g)
print("RESULT formato", g.width(), g.height(), "render", ref, "plate", px(read))
assert (g.width(), g.height()) == (read.width(), read.height())

with g:  # valores pasados como argumento al crear nodos: Nuke ignora algunos en silencio
    kw = {"bg": nuke.allNodes("Multiply")[0]["value"].value(), "mix": nuke.toNode("SHARP_grilla_over")["mix"].value(),
          "grid": nuke.allNodes("Grid")[0]["color"].value(), "hold": nuke.allNodes("FrameHold")[0]["first_frame"].value()}
print("RESULT knobs al crear:", kw)
assert kw["bg"] in (0, [0, 0, 0, 0]) and abs(kw["mix"] - 0.8) < 1e-6 and kw["grid"][3] == 1 and kw["hold"] == first

# el render calza con el plate (sin corrimiento): todo lo de las cards depende de esto
import random  # noqa: E402
random.seed(1)
probe = [(random.uniform(200, 3640), random.uniform(1000, 1160)) for _ in range(150)]
err = {dy: sum(abs(g.sample("rgba.green", x, y) - read.sample("rgba.green", x, y + dy)) for x, y in probe)
       for dy in list(range(-96, 97, 8)) + [-840, 840]}
best = min(err, key=err.get)
print("RESULT corrimiento render/plate:", best, "px (error %.3f vs %.3f a +-840)" % (err[best], min(err[840], err[-840])))
assert best == 0, "el render tiene que calzar con el plate"

g["sharp_cam_height"].setValue(1.7)
node.orient(g)
assert px(g) == ref, ("la escala cambio el render", px(g), ref)
print("RESULT altura 1.7:", g["sharp_status"].value())

g["sharp_adj_rot"].setValue([0.5, 10, -0.3])  # ajuste manual: gira todo el mundo, cámara incluida
g["sharp_adj_pos"].setValue([1, 0.2, -2])
node.apply_orient(g)
with g:
    rot = nuke.toNode("SHARP_mundo")["rotate"].value()
assert abs(rot[1] - 10) < 1e-9 and max(abs(a - b) for a, b in zip(px(g), ref)) < 1e-3, ("el ajuste cambió el render", px(g), ref)
print("RESULT ajuste manual OK:", [round(v, 2) for v in rot])

import numpy as np  # noqa: E402

# card en la pared de ladrillo de la izquierda: vertical, con el borde de abajo horizontal
g["sharp_pick"].setValue([450, 1150])
card = node.create_card(g)
R = core.rot_zxy(*card["rotate"].value())
print("RESULT card pared:", card["label"].value(), "normal", R[:, 2].round(3), "eje x", R[:, 0].round(3))
assert abs(R[1, 2]) < 0.2 and abs(R[1, 0]) < 1e-6, "pared vertical y card nivelada"
before = card["translate"].value()
g["sharp_pick"].setValue([600, 1100])  # arrastrar el punto: la card viva lo sigue
t0 = time.time()
node.update_card(g)
print("RESULT reajuste en %.3f s" % (time.time() - t0))
assert card["translate"].value() != before
g["sharp_card_spin"].setValue(30)
node.update_card(g)
assert abs(core.rot_zxy(*card["rotate"].value())[1, 0]) > 0.3, "spin gira en el plano"
g["sharp_card_spin"].setValue(0)
node.update_card(g)

# el GeoCard real (puntos del USD) visto por la cámara de SHARP: centro en el punto, esquinas = la grilla
from pxr import Usd, UsdGeom  # noqa: E402
with g:
    grid, ax = nuke.toNode("SHARP_card_grilla"), nuke.toNode("SHARP_mundo")
    scam = nuke.toNode(node._job(g)["cam"])
    assert not grid["disable"].value() and not nuke.toNode("SHARP_grilla_over")["disable"].value()
Rw, Tw = core.rot_zxy(*ax["rotate"].value()), np.array(ax["translate"].value())
W, H = g.width(), g.height()
f_px = scam["focal"].value() / scam["haperture"].value() * W


def proj(p):
    d = Rw.T @ (np.asarray(p)[:3] - Tw)
    return np.array([W / 2 + f_px * d[0] / -d[2], H / 2 + f_px * d[1] / -d[2]])


prim = next(p for p in card.getStage().Traverse() if p.IsA(UsdGeom.Mesh))
lp = np.array(UsdGeom.Mesh(prim).GetPointsAttr().Get())
wp = np.c_[lp, np.ones(len(lp))] @ np.array(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default()))
usd = [proj(wp[np.argmin(lp[:, 0] * sx + lp[:, 1] * sy)]) for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
pin = [np.array(grid["to%d" % i].value()) for i in range(1, 5)]
center = proj(wp[:, :3].mean(0))
print("RESULT GeoCard visto: centro", center.round(1), "punto", g["sharp_pick"].value(),
      "esquinas USD vs grilla", max(np.linalg.norm(a - b) for a, b in zip(usd, pin)).round(3))
assert np.linalg.norm(center - g["sharp_pick"].value()) < 1, "el centro de la card tiene que caer en el punto"
assert max(np.linalg.norm(a - b) for a, b in zip(usd, pin)) < 0.5, "la grilla tiene que calzar con la card"
# lo que dibuja la grilla cae dentro de las esquinas
xs, ys = [p[0] for p in pin], [p[1] for p in pin]
hits = [(x, y) for x in np.arange(min(xs) - 40, max(xs) + 40, 6) for y in np.arange(min(ys) - 40, max(ys) + 40, 6)
        if grid.sample("rgba.alpha", x, y) > 0.3]
hx, hy = zip(*hits)
print("RESULT grilla dibujada: bbox", (min(hx), min(hy), max(hx), max(hy)), "esquinas", (min(xs), min(ys), max(xs), max(ys)))
assert min(hx) > min(xs) - 10 and max(hx) < max(xs) + 10 and min(hy) > min(ys) - 10 and max(hy) < max(ys) + 10
assert max(hx) - min(hx) > 0.8 * (max(xs) - min(xs)), "la grilla tiene que cubrir la card"
fixed = card
was = [np.array(grid["to%d" % i].value()) for i in range(1, 5)]
card2 = node.create_card(g)  # la nueva pasa a ser la viva; la anterior queda fija, con su grilla
with g:
    fpin = nuke.toNode("SHARP_card_fija1")
    assert fpin is not None and fpin in [nuke.toNode("SHARP_grilla_over").input(i) for i in range(3, 5)]
err = max(np.linalg.norm(np.array(fpin["to%d" % i].value()) - was[i - 1]) for i in range(1, 5))
print("RESULT grilla de la card fija: dif con la que tenía de viva", round(err, 3), "px")
assert err < 0.5
g["sharp_pick"].setValue([450, 1150])
node.update_card(g)
assert fixed["translate"].value() != card2["translate"].value()

# card en el piso de la calle: horizontal y a la altura del suelo (0.2 por el "mover escena")
g["sharp_pick"].setValue([1700, 170])
node.update_card(g)
n = core.rot_zxy(*card2["rotate"].value())[:, 2]
print("RESULT card piso:", card2["label"].value(), "normal", n.round(3), "y", round(card2["translate"].value(1), 3))
assert n[1] > 0.98 and abs(card2["translate"].value(1) - 0.2) < 0.15, "el piso tendría que quedar horizontal en Y≈0.2"
g["sharp_card_grid"].setValue(False)
for c in (fixed, card2):
    nuke.delete(c)

# --- medidas del set: A-B sobre los splats; fijar escala cambia la altura de la cámara y no el render
g["sharp_meas_a"].setValue([0.3 * read.width(), 0.3 * read.height()])
g["sharp_meas_b"].setValue([0.7 * read.width(), 0.3 * read.height()])
h0, d0, before = g["sharp_cam_height"].value(), node.update_measure(g), px(g)
g["sharp_meas_len"].setValue(1.37 * d0)
node.fix_scale(g)
print("RESULT medida:", round(d0, 3), "->", g["sharp_meas_info"].value())
assert abs(node.update_measure(g) - 1.37 * d0) < 1e-6 and max(abs(a - b) for a, b in zip(px(g), before)) < 1e-3
g["sharp_meas_len"].setValue(0)
g["sharp_cam_height"].setValue(h0)
node.apply_orient(g)
# --- fin medidas

made = node.export(g, node.EXPORTS[-1])  # escena completa afuera: su SplatRender tiene que dar lo mismo
sr_out = next(n for n in made if n.Class() == "SplatRender")
diff = max(abs(a - b) for a, b in zip(px(sr_out), ref))
print("RESULT escena afuera:", [n.Class() for n in made], "dif max", diff)
assert diff < 1e-3 and any(n.Class() == "ReadGeo2" for n in made), "la escena sacada tiene que dar el mismo render"
for n in made:
    nuke.delete(n)

# --- juntar: un PLY ya llevado al mundo, sin transform, se ve igual que el nodo desde su cámara
made = node.export(g, node.EXPORTS[-1])
sr_j = next(n for n in made if n.Class() == "SplatRender")
gr_j, gt_j = next(n for n in made if n.Class() == "GeoReference"), next(n for n in made if n.Class() == "GeoTransform")
geo_j, R_j, s_j, T_j = node._world(g)
one = os.path.join(tmp, "uno_en_el_mundo.ply").replace("\\", "/")
n_one, _ = core.merge_plys([(geo_j["file_path"].value(), R_j, s_j, T_j)], one)
gr_j["file_path"].setValue(one)
for k, v in (("rotate", [0, 0, 0]), ("translate", [0, 0, 0]), ("uniform_scale", 1)):
    gt_j[k].setValue(v)
diff = max(abs(a - b) for a, b in zip(px(sr_j), ref))
print("RESULT juntar, PLY en el mundo vs nodo: dif max", diff)
assert diff < 1e-2, "el PLY llevado al mundo tiene que verse igual"
for n in made:
    nuke.delete(n)
read.setSelected(True)
g2 = node.create()
g2["sharp_focal"].setValue(g["sharp_focal"].value())
node._build(g2, paths["nk"], dict(version=1, frame=node._job(g)["frame"], ply=node._job(g)["ply"], status="v001"))
g2["sharp_adj_pos"].setValue([5, 0, 0])
node.apply_orient(g2)
joined = node.merge([g, g2])
joined["sharp_merge_tol"].setValue(0)
node.merge(gr=joined)  # tolerancia 0: quedan todos, cada uno en su mundo
P_j, _ = core.read_ply(joined["file_path"].value())
print("RESULT juntar dos nodos:", joined["label"].value())
assert len(P_j) == 2 * n_one and abs((P_j[n_one:, 0] - P_j[:n_one, 0]).mean() - 5) < 1e-3
g2["sharp_adj_pos"].setValue([0, 0, 0])
node.apply_orient(g2)
joined["sharp_merge_tol"].setValue(10)
first_ply = joined["file_path"].value()
node.merge(gr=joined)  # la misma vista dos veces: lo visible queda una vez (lo escondido, repetido)
n_same = len(core.read_ply(joined["file_path"].value())[0])
print("RESULT juntar el mismo nodo dos veces:", joined["label"].value())
assert n_same < 1.2 * n_one and not os.path.exists(first_ply), "volver a juntar borra el PLY anterior que nadie usa"
os.remove(joined["file_path"].value())
for n in (joined, g2):
    nuke.delete(n)
g.setSelected(True)
# --- fin juntar

# --- forma: una FieldShape recorta igual que su test en numpy y da el matte en el alpha; el rgb no cambia
geo_f, R_f, s_f, T_f = node._world(g)
W_f, H_f = read.width(), read.height()
with g:
    cam_f = nuke.toNode(node._job(g)["cam"])
f_f = cam_f["focal"].value() / cam_f["haperture"].value() * W_f
u_f, v_f, Q_f = node._projected(geo_f["file_path"].value(), f_f, W_f, H_f)
near = np.flatnonzero((abs(u_f - W_f / 2) < 15) & (abs(v_f - H_f / 2) < 15))
front = near[np.argmax(Q_f[near, 2])]  # el splat visible en el centro del cuadro (el más cercano)
c_f = core.to_world(Q_f[front][None], R_f, s_f, T_f)[0]
fs = nuke.nodes.FieldShape()
fs["shape"].setValue("sphere")
fs["radius"].setValue(0.15 * s_f * -Q_f[front, 2])
fs["translate"].setValue([float(v) for v in c_f])
g.setInput(3, fs)
shape = node._shape(g)
print("RESULT forma leída:", shape["shape"], "radio", round(shape["radius"], 3), "traslación", shape["matrix"][3::4][:3])
assert np.allclose(shape["matrix"][3::4][:3], c_f, atol=1e-4), "la matriz por Tcl tiene que traer la traslación"
Pw_f = core.to_world(core.read_ply(geo_f["file_path"].value())[0], R_f, s_f, T_f)
n_in = int(core.inside_shape(Pw_f, shape).sum())
g["sharp_crop_with"].setValue("forma")
g["sharp_crop_on"].setValue(True)
node.apply_crop(g)
print("RESULT recorte con forma:", g["sharp_crop_info"].value(), "| numpy:", n_in)
assert "quedan %d" % n_in in g["sharp_crop_info"].value()
g["sharp_crop_on"].setValue(False)
alpha0 = g.sample("rgba.alpha", 40, 40)
g["sharp_matte_on"].setValue(True)
node.apply_crop(g)
a_in, a_out = g.sample("rgba.alpha", W_f / 2, H_f / 2), g.sample("rgba.alpha", 40, 40)
print("RESULT matte:", g["sharp_matte_info"].value(), "alpha centro %.3f, esquina %.3f" % (a_in, a_out))
assert a_in > 0.5 and a_out < 0.05 and px(g) == ref, "matte en el alpha, rgb sin cambios"
fs["radius"].setValue(0.3 * s_f * -Q_f[front, 2])  # cambiar la forma rehace el matte (en la GUI lo hace shape_changed)
with g:
    mpath = nuke.toNode("SHARP_matte_geo")["file_path"].value()
node.apply_crop(g)
with g:
    assert nuke.toNode("SHARP_matte_geo")["file_path"].value() != mpath and not os.path.exists(mpath), "el matte viejo se borra"
g["sharp_matte_on"].setValue(False)
node.apply_crop(g)
assert g.sample("rgba.alpha", 40, 40) == alpha0 and px(g) == ref, "sin matte vuelve el alpha del render"
nuke.delete(fs)
# --- fin forma

# --- proxy: un GeoReference sacado con Crear cambia a una copia liviana y vuelve al completo
made = node.export(g, "Cámara + splats")
gr_p = next(n for n in made if n.Class() == "GeoReference")
full = gr_p["file_path"].value()
gr_p["sharp_proxy_n"].setValue(100000)
gr_p["sharp_proxy_on"].setValue(True)
node.apply_proxy(gr_p)
proxy = gr_p["file_path"].value()
print("RESULT proxy:", gr_p["sharp_proxy_info"].value(), os.path.basename(proxy))
assert proxy != full and len(core.read_ply(proxy)[0]) == 100000
gr_p["sharp_proxy_on"].setValue(False)
node.apply_proxy(gr_p)
assert gr_p["file_path"].value() == full and not os.path.exists(proxy) and os.path.exists(full)
for n in made:
    nuke.delete(n)
# --- fin proxy

# --- fotos de set: la Camera3 que arma _photo_nodes desde una pose de COLMAP es esa cámara en Nuke
R_c, C_c = core.rot_zxy(-12, 130, 7), np.array([1.5, 2.0, -3.0])
R_b, C_b = core.colmap_to_nuke(core.nuke_to_colmap(R_c, C_c))
cam_c = nuke.nodes.Camera3()
cam_c["rot_order"].setValue("ZXY")
cam_c["rotate"].setValue(list(core.euler_zxy(R_b)))
cam_c["translate"].setValue([float(v) for v in C_b])
R_n, C_n = core.cam_pose(cam_c["world_matrix"].valueAt(nuke.frame()))
assert np.allclose(R_n, R_c, atol=1e-6) and np.allclose(C_n, C_c, atol=1e-6), "la cámara de la foto quedó mal puesta"
nuke.delete(cam_c)
print("RESULT cámara de foto desde COLMAP OK")
# --- fin fotos de set

# --- survey: los user tracks de un CameraTracker reciben su posición sobre el splat; la Scene vuelve a cero
ct = nuke.nodes.CameraTracker()
ct.setInput(0, read)
ct["uniform_scale"].setValue(10)
f0, W0, H0 = node._job(g)["frame"], read.width(), read.height()
picks = [(0.3 * W0, 0.3 * H0), (0.7 * W0, 0.3 * H0), (0.5 * W0, 0.42 * H0), (5 * W0, 5 * H0)]  # el último, fuera del cuadro
# sin ventana, addUserTrack no crea filas en un nodo nuevo: la tabla se escribe como la guarda el .nk
ut_text = ct["userTracks"].toScript()
ct["userTracks"].fromScript(ut_text.replace("{ 1 15 0 }", "{ 1 15 %d }" % len(picks), 1)[:ut_text.rstrip().rfind("}")].rstrip() + "".join(
    ' { 1 "user %d" {curve x%d %f} {curve x%d %f} {curve x%d 0} {curve x%d 0} {curve x%d 0} {curve x%d 0} 0 0 0 0 0 %d 0 }\n'
    % (i + 1, f0, x, f0, y, f0, f0, f0, f0, f0) for i, (x, y) in enumerate(picks)) + "}\n")
r = node.survey([g, ct], ask=False)
print("RESULT survey:", r["text"].replace("\n", " | "))
assert len(r["done"]) == 3 and r["reset"] == ["uniform_scale"] and ct["uniform_scale"].value() == 1, r
ct.showControlPanel()
ix = int([k for k in ct.linkableKnobs(nuke.KnobType.eXYKnob) if len(k.indices()) == 2][0].indices()[0])
_, R_, s_, T_ = node._world(g)
with g:
    scam_ = nuke.toNode(node._job(g)["cam"])
want = node._fit_at(g, node._job(g), scam_, picks[0], W0 / 100.0, R_, s_, np.array(T_), upright=False)["translate"]
got = [ct["userTracks"].value(ix + c) for c in (7, 8, 9)]
assert ct["userTracks"].value(ix + 6) == 1 and np.allclose(got, want, atol=1e-4), (got, want)
ct.hideControlPanel()
nuke.delete(ct)
# --- fin survey

# --- relight: Crear > Setup de relight saca una copia con normales y una luz que se suma al plate y sigue a la escena
made = node.export(g, "Setup de relight (luz sobre los splats)")
cls = {n.Class(): n for n in made}
gr_r, sr_r, add_r, light_r, hold_r = (cls[c] for c in ("GeoReference", "SplatRender", "Merge2", "GeoDistantLight", "FrameHold"))
assert "_luz_" in gr_r["file_path"].value() and any(
    a.GetName() == "normals" for p in gr_r.getStage().Traverse() for a in p.GetAttributes()), "sin normales, el relight sale negro"
lit = [sr_r.sample("rgba.red", x, y) for x, y in pts]
print("RESULT relight: luz sola", [round(v, 3) for v in lit])
assert max(lit) > 0 and all(abs(add_r.sample("rgba.red", x, y) - v - hold_r.sample("rgba.red", x, y)) < 1e-3
                            for (x, y), v in zip(pts, lit)), "la luz nueva se suma al plate"
rot0, lr0 = g["sharp_adj_rot"].value(), light_r["rotate"].value()
g["sharp_adj_rot"].setValue([rot0[0], rot0[1] + 30, rot0[2]])
node.apply_orient(g)
assert light_r["rotate"].value() != lr0, "la luz sigue a la escena"
g["sharp_adj_rot"].setValue(rot0)
node.apply_orient(g)
luz_ply = gr_r["file_path"].value()
for n in made:
    nuke.delete(n)
os.remove(luz_ply)
# --- fin relight

# --- proyección: desde el proyector, el render es el plate (la card de fondo tapa los hoyos de la malla)
g["sharp_card_grid"].setValue(True)
g["sharp_pick"].setValue([450, 1150])  # card en la pared: tiene que venir en el setup
gcard = node.create_card(g)
made = node.export(g, node.EXPORTS[3])
sr_p = next(n for n in made if n.Class() == "ScanlineRender")
alpha = [sr_p.sample("rgba.alpha", x, y) for x, y in pts]
diff = max(abs(sr_p.sample("rgba.red", x, y) - read.sample("rgba.red", x, y)) for x, y in pts)
print("RESULT proyección:", [n.Class() for n in made], "alpha", [round(a, 3) for a in alpha], "dif max", diff)
assert min(alpha) > 0.99 and diff < 1e-2, "proyectar y renderizar con la misma cámara tiene que dar el plate"
pc = next(n for n in made if n.name() == gcard.name() + "_proy")
assert all(pc[k].value() == gcard[k].value() for k in ("translate", "rotate", "scaling"))
only = nuke.nodes.ScanlineRender()  # solo la card de la pared: tiene que cubrir lo que marca la grilla, y nada más
for i, n in enumerate((sr_p.input(0), next(m for m in made if m.Class() == "ApplyMaterial" and m.input(0) is pc),
                       sr_p.input(2))):
    only.setInput(i, n)
with g:
    corners = np.array([nuke.toNode("SHARP_card_grilla")["to%d" % i].value() for i in range(1, 5)])
c0 = corners.mean(0)
inner = [c0 + 0.8 * (p - c0) for p in corners]
outer = [c0 + 1.25 * (p - c0) for p in corners]
a_in = [only.sample("rgba.alpha", x, y) for x, y in inner]
a_out = [only.sample("rgba.alpha", x, y) for x, y in outer if 0 <= x < g.width() and 0 <= y < g.height()]
d_in = max(abs(only.sample("rgba.red", x, y) - read.sample("rgba.red", x, y)) for x, y in inner)
print("RESULT card de la pared en el setup: alpha dentro", [round(a, 2) for a in a_in], "fuera", [round(a, 2) for a in a_out],
      "dif plate", round(d_in, 4))
assert min(a_in) > 0.99 and max(a_out + [0]) < 0.01 and d_in < 1e-2
rcam = next(n for n in made if n.name().startswith(g.name() + "_rendercam"))
rcam["translate"].setValue(rcam["translate"].value(0) + 0.3, 0)
assert max(abs(sr_p.sample("rgba.red", x, y) - read.sample("rgba.red", x, y)) for x, y in pts) > 1e-2, "sin parallax"
for n in made + [gcard, only]:
    nuke.delete(n)
g["sharp_card_grid"].setValue(False)
# --- fin proyección

# --- sigue al mundo: lo sacado con Crear (cámara, splats, proxy, setup, cards) sigue a los controles de la escena
adj0 = [list(g["sharp_adj_rot"].value()), list(g["sharp_adj_pos"].value()), g["sharp_cam_height"].value()]
g["sharp_pick"].setValue([450, 1150])
fixed = node.create_card(g)
g["sharp_pick"].setValue([600, 1100])
live_card = node.create_card(g)  # la primera queda fija
made = node.export(g, node.EXPORTS[-1]) + node.export(g, node.EXPORTS[3])
sr_out = next(n for n in made if n.Class() == "SplatRender")
sr_p = next(n for n in made if n.Class() == "ScanlineRender")
cam_out = made[0]


def rel(n):  # posición de n vista desde la cámara sacada, en metros de SHARP
    with g:
        s_ = nuke.toNode("SHARP_mundo")["uniform_scale"].value()
    Rc, Tc = core.cam_pose(cam_out["world_matrix"].valueAt(nuke.frame()))
    return Rc.T @ (np.array(n["translate"].value()) - Tc) / s_


before = [rel(n) for n in (fixed, next(n for n in made if n.name().startswith(g.name() + "_fondo")))]
g["sharp_adj_rot"].setValue([5, 40, -3])
g["sharp_adj_pos"].setValue([1.5, -0.3, 2])
g["sharp_cam_height"].setValue(2.2)
node.apply_orient(g)
with g:
    ax, scam = nuke.toNode("SHARP_mundo"), nuke.toNode(node._job(g)["cam"])
xf = next(n for n in made if n.Class() == "GeoTransform")
d_xf = max(float(np.abs(core.rot_zxy(*xf["rotate"].value()) - core.rot_zxy(*ax["rotate"].value())).max()),
           max(abs(a - b) for a, b in zip(xf["translate"].value(), ax["translate"].value())),
           abs(xf["uniform_scale"].value() - ax["uniform_scale"].value()))
(Ra, Ta), (Rb, Tb) = core.cam_pose(cam_out["world_matrix"].valueAt(nuke.frame())), core.cam_pose(scam["world_matrix"].valueAt(nuke.frame()))
d_cam = max(float(np.abs(Ra - Rb).max()), float(np.abs(Ta - Tb).max()))
d_rel = max(float(np.abs(a - rel(n)).max()) for a, n in zip(before, (fixed, next(n for n in made if n.name().startswith(g.name() + "_fondo")))))
d_sr = max(abs(a - b) for a, b in zip(px(sr_out), ref))
d_pr = max(abs(sr_p.sample("rgba.red", x, y) - read.sample("rgba.red", x, y)) for x, y in pts)
print("RESULT sigue al mundo: splats", d_xf, "cámara", d_cam, "cards", d_rel, "| render escena", d_sr, "proyección", d_pr)
assert max(d_xf, d_cam, d_rel) < 1e-4 and d_sr < 1e-3 and d_pr < 1e-2
assert abs(xf["uniform_scale"].value() - 1) > 0.05, "la altura tenía que escalar la escena sacada"
g["sharp_adj_rot"].setValue(adj0[0])
g["sharp_adj_pos"].setValue(adj0[1])
g["sharp_cam_height"].setValue(adj0[2])
node.apply_orient(g)
for n in made + [fixed, live_card]:
    nuke.delete(n)
g["sharp_card_grid"].setValue(False)
# --- fin sigue al mundo
g["sharp_export_rec709"].setValue(True)
prev = node.export(g, node.EXPORTS[1])
gr = next(n for n in prev if n.Class() == "GeoReference")
P, _ = core.read_ply(gr["file_path"].value())
print("RESULT previs Rec.709:", os.path.basename(gr["file_path"].value()), len(P), "splats")
assert gr["file_path"].value().endswith("_rec709.ply") and len(P) > 1000
for n in prev:
    nuke.delete(n)
cam = node.export(g, node.EXPORTS[0])[0]  # solo la cámara
g.setInput(1, cam)
node._wire_cam(g)
with g:
    assert nuke.toNode("SplatRender").input(1).name() == "cam"
diff = max(abs(a - b) for a, b in zip(px(g), ref))
print("RESULT cámara afuera, dif max", diff)
assert diff < 1e-3, "la cámara sacada tiene que dar el mismo render"

cam["translate"].setValue(cam["translate"].value(0) + 0.3, 0)  # vista nueva
print("RESULT cámara movida 0.3 m:", px(g))

# --- matchmove: un track sintético (cámara + nube en OBJ) con pose y escala conocidas
g.setInput(1, None)
R0, T0, s0 = core.rot_zxy(4, -25, 2), np.array([3.0, 1.2, -6.0]), 0.37
tcam = nuke.nodes.Camera3(name="track_cam")
tcam["rot_order"].setValue("ZXY")
tcam["rotate"].setValue(list(core.euler_zxy(R0)))
tcam["translate"].setValue(list(T0))
with g:
    scam = nuke.toNode(node._job(g)["cam"])
for k in ("focal", "haperture", "vaperture"):
    tcam[k].setValue(scam[k].value())
Pc, _ = core.read_ply(node._job(g)["ply"])
Pw = s0 * Pc[np.random.default_rng(0).choice(len(Pc), 3000, replace=False)] @ R0.T + T0
obj = os.path.join(tmp, "track_points.obj").replace("\\", "/")
with open(obj, "w") as f:
    f.writelines("v %f %f %f\n" % tuple(p) for p in Pw)
pts_node = nuke.nodes.ReadGeo2(file=obj)
g["sharp_crop_on"].setValue(True)  # caja ajustada en el mundo nivelado: al cambiar de mundo se reajusta
node.fit_crop(g)
g["sharp_world"].setValue(node.WORLDS[1])
dot_c, dot_p = nuke.nodes.Dot(), nuke.nodes.Dot()  # con Dots en el medio tiene que leer igual la cámara y los puntos
dot_c.setInput(0, tcam)
dot_p.setInput(0, pts_node)
g.setInput(1, dot_c)
g.setInput(2, dot_p)
g["sharp_focal"].setValue(1)
node.fill_lens(g)
assert abs(g["sharp_focal"].value() - tcam["focal"].value()) < 1e-3, "el lente tiene que salir de la cámara detrás del Dot"
node.orient(g)
track = node._job(g).get("track")
print("RESULT matchmove:", g["sharp_status"].value())
kept = int(re.search(r"quedan (\d+)", g["sharp_crop_info"].value()).group(1))
print("RESULT recorte tras cambiar de mundo:", g["sharp_crop_info"].value())
assert kept > 0.5 * len(Pc), "la caja tenía que reajustarse al mundo del track"
assert track and abs(track["scale"] / s0 - 1) < 0.03, ("escala por puntos", track, node._job(g).get("floor_note"))
assert not track.get("ply_fix") and "ya calza" in track["note"], "puntos exactos: la profundidad no se toca"
with g:
    ax = nuke.toNode("SHARP_mundo")
assert np.allclose(core.rot_zxy(*ax["rotate"].value()), R0, atol=1e-6) and np.allclose(ax["translate"].value(), T0)
diff = max(abs(a - b) for a, b in zip(px(g), ref))
print("RESULT matchmove, render con la cámara del track: dif max", diff)
assert diff < 1e-3, "en el cuadro generado, la cámara del track tiene que ver lo mismo que la de SHARP"
g["sharp_card_grid"].setValue(True)  # la grilla de la card se ve en el cuadro generado y en los otros no
g["sharp_pick"].setValue([450, 1150])
mcard = node.create_card(g)
f0 = node._job(g)["frame"]
with g:
    mrg, pin = nuke.toNode("SHARP_grilla_over"), nuke.toNode("SHARP_card_grilla")
print("RESULT grilla en matchmove: pin", not pin["disable"].value(), "| merge apagado en", f0, mrg["disable"].valueAt(f0),
      "y en", f0 + 1, mrg["disable"].valueAt(f0 + 1))
assert not pin["disable"].value() and not mrg["disable"].valueAt(f0) and mrg["disable"].valueAt(f0 + 1)
nuke.delete(mcard)
g["sharp_card_grid"].setValue(False)
g["sharp_mm_scale"].setValue(1.5)
node.apply_orient(g)
assert abs(ax["uniform_scale"].value() - 1.5 * track["scale"]) < 1e-9 and max(abs(a - b) for a, b in zip(px(g), ref)) < 1e-3
g.setInput(2, None)  # sin puntos: escala por el piso (este track no lo tiene en Y=0, solo se informa)
node.orient(g)
print("RESULT matchmove sin puntos:", g["sharp_status"].value())
g["sharp_crop_on"].setValue(False)
node.apply_crop(g)
# track llevado al splat: la escena queda nivelada, el render usa la cámara del track tal cual (sin emparentar
# nada) y Crear la saca colgada de un Axis que sigue a los controles, o horneada
g["sharp_mm_scale"].setValue(1)
g.setInput(2, dot_p)
g["sharp_to_splat"].setValue(True)
node.orient(g)
with g:
    ax, sr = nuke.toNode("SHARP_mundo"), nuke.toNode("SplatRender")
    scam = nuke.toNode(node._job(g)["cam"])
    assert sr.input(1).name() == "cam" and sr.input(2).name() == "SHARP_track_splats", "el render usa el track tal cual"
print("RESULT track al splat:", g["sharp_status"].value())
assert not np.allclose(core.rot_zxy(*ax["rotate"].value()), R0, atol=1e-3), "SHARP_mundo queda nivelado, no en la pose del track"
ff = node._job(g)["frame"]


def same_view(c):  # la cámara llevada al splat, en el cuadro generado, es la de SHARP
    (Ra, Ta), (Rb, Tb) = core.cam_pose(c["world_matrix"].valueAt(ff)), core.cam_pose(scam["world_matrix"].valueAt(ff))
    return float(np.abs(Ra - Rb).max()), float(np.abs(Ta - Tb).max())


diff = max(abs(a - b) for a, b in zip(px(g), ref))
live = node.export(g, "Track en el mundo del splat")
axn, lcam, lgeo = live
assert lcam.input(0) is axn and abs(axn["uniform_scale"].value() * s0 / ax["uniform_scale"].value() - 1) < 0.03
v1 = same_view(lcam)
setup = node.export(g, node.EXPORTS[3])  # el setup de proyección renderiza con el track llevado al splat
rs = next(n for n in setup if n.Class() == "ScanlineRender")
assert rs.input(2).input(0) is axn, "el setup tiene que renderizar con la cámara del track colgada del Axis"
for n in setup:
    nuke.delete(n)
g["sharp_adj_rot"].setValue([0, 25, 0])  # reorientar: el Axis sigue y la cámara sacada sigue calzando
g["sharp_adj_pos"].setValue([2, 0, -1])
node.apply_orient(g)
diff2 = max(abs(a - b) for a, b in zip(px(g), ref))
v2 = same_view(lcam)
print("RESULT track al splat: render dif", diff, "| tras girar y mover", diff2, "| cámara sacada (giro, posición)", v1, v2)
assert diff < 1e-3 and diff2 < 1e-3 and max(v1 + v2) < 1e-4
assert lgeo["translate"].hasExpression(), "los puntos siguen al Axis"
baked = node.export(g, "Track horneado en el mundo del splat")
bcam = next(n for n in baked if "haperture" in n.knobs())
vb = same_view(bcam)
print("RESULT track horneado:", [n.Class() for n in baked], "(giro, posición)", vb)
assert bcam.input(0) is None and max(vb) < 1e-4 and len(baked) == 2 and not baked[1]["translate"].hasExpression()
for n in baked + live:
    nuke.delete(n)
g["sharp_to_splat"].setValue(False)
g["sharp_adj_rot"].setValue([0.5, 10, -0.3])
g["sharp_adj_pos"].setValue([1, 0.2, -2])
g["sharp_world"].setValue(node.WORLDS[0])
g.setInput(1, cam)
node.orient(g)
for n in (tcam, pts_node, dot_c, dot_p):
    nuke.delete(n)
# --- fin matchmove

# --- archivos: limpiar borra solo las versiones viejas de este nodo que ningún nodo usa
job0 = node._job(g)
fake = []
for v in (1, 2):
    st = os.path.join(tmp, "carpeta", "sharp_%s_f0001_v%03d_1" % (g.name(), v)).replace("\\", "/")
    os.makedirs(os.path.dirname(st), exist_ok=True)
    for suf in ("_nuke.ply", "_nuke_proxy_mesh.obj", "_nuke_camera.nk"):
        with open(st + suf, "wb") as f:
            f.write(b"x" * 1000)
    fake.append(st)
crear = nuke.nodes.ReadGeo2(file=fake[1] + "_nuke_proxy_mesh.obj")  # la v002 la usa un nodo sacado con Crear
node._save_job(g, dict(job0, stems=fake + node._stems(job0)))
node.dir_info(g)
print("RESULT archivos:", g["sharp_dir_info"].value())
assert g["sharp_dir_info"].value().startswith("3 versiones")
assert node.clean(g, confirm=False) == 1
assert not node.core.version_files(fake[0]) and node.core.version_files(fake[1]) and os.path.isfile(job0["ply"])
node.dir_info(g)
print("RESULT tras limpiar:", g["sharp_dir_info"].value())
node._save_job(g, job0)
nuke.delete(crear)
# --- fin archivos

name = g.name()
nuke.scriptSaveAs(os.path.join(tmp, "sharp_test.nk").replace("\\", "/"), overwrite=1)  # en -t, scriptSave() no escribe el grafo
nuke.scriptClear()
try:
    nuke.scriptOpen(os.path.join(tmp, "sharp_test.nk").replace("\\", "/"))
except RuntimeError as exc:  # en -t puede quejarse y cargar igual
    print("RESULT scriptOpen dijo:", exc)
g = nuke.toNode(name)
assert node._job(g)["ply"] == paths["ply"] and "sharp_generate" in g.knobs()
print("RESULT reabierto OK:", g["sharp_status"].value())
print("RESULT TODO OK")
