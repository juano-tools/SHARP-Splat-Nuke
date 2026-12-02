"""Nodo SHARP Splat (Group): un cuadro del plate -> Gaussian splats HDR con SHARP-HDR -> SplatRender.

Entradas: plate (la imagen), cam (opcional: una cámara propia para vistas nuevas, o la cámara de un
matchmove) y puntos (opcional: la nube de puntos de ese matchmove, para la escala). Salida: el render de
los splats. "Generar" corre SHARP en el cuadro elegido y rearma el interior; en el mundo nivelado el piso
se nivela solo y la escena queda en metros; en el del matchmove, la escena calza con la cámara del track.
"""

import base64
import json
import os
import re
import shutil
import tempfile
import threading
import time
import zlib

import nuke

from . import __version__, colmap, core

GREEN, AMBER = "#7fd1a8", "#f2a65a"  # los colores del ícono

KEEP = ("plate", "cam", "puntos", "forma", "Output1")  # lo único del interior que Generar no borra
WORLDS = ["splat", "matchmove"]
CARD_KNOBS = ("sharp_pick", "sharp_card_radius", "sharp_card_size", "sharp_card_spin", "sharp_card_upright")  # mueven la card viva
MEAS_KNOBS = ("sharp_meas_a", "sharp_meas_b", "sharp_meas_len")
# ancho del campo que ajusta la profundidad a los puntos del track (fracción del ancho de la imagen). Medido en un
# plano real con ~3600 puntos: 0,03 baja la dispersión a la mitad y mejora el render en otros cuadros; más fino
# predice mejor los puntos pero abolla las superficies entre ellos y el render empeora.
DEPTH_SIGMA = 0.03
EXPORTS = ["Cámara", "Cámara + splats", "Cámara + proxy", "Setup de proyección (proxy + card)",
           "Setup de relight (luz sobre los splats)",
           "Track en el mundo del splat", "Track horneado en el mundo del splat", "Escena completa (con SplatRender)"]

# Ajustes de SharpHDR_Predict: nombre visible, descripción y rango (los min/max de SHARP-HDR).
ISO_MAIN = ["alpha_clip", "edge_erode", "black_clip"]  # aislar objeto: a la vista; el resto, plegado
ISO_MORE = [n for n, _ in core.SETTINGS[core.SETTINGS.index((core.ISOLATION_FROM, dict(core.SETTINGS)[core.ISOLATION_FROM])):]
            if n not in ISO_MAIN]
PARAMS = {
    "opacity": ("opacidad", "Multiplica la opacidad de todos los splats. Más alto = superficies más sólidas,\n"
                "con menos huecos que dejan ver a través.", 0.1, 5),
    "thickness": ("tamaño", "Multiplica el tamaño de todos los splats. Súbelo un poco si aparecen huecos\n"
                  "al mover la cámara.", 0.5, 3),
    "sharpness": ("nitidez", "Enfoque (unsharp mask) que se aplica al color HDR antes de pasarlo a los splats.", 0, 1),
    "export_proxy_obj": ("crear proxy", "Escribe una malla liviana (.obj) hecha con la profundidad de los splats,\n"
                         "para proyectar o hacer layout. Se saca con 'Cámara + proxy'.", 0, 1),
    "proxy_grid_res": ("resolución", "Vértices a lo ancho de la malla proxy.", 32, 512),
    "alpha_clip": ("umbral alpha", "Borra los splats donde el alpha está bajo este valor.", 0, 0.99),
    "edge_erode": ("achicar borde (px)", "Achica el matte estos píxeles para que no se cuele el fondo en el borde.", 0, 15),
    "black_clip": ("quitar negros", "Borra los splats casi negros bajo este valor (halos oscuros o fondo que se cuela).", 0, 0.5),
    "prune_occluded": ("limpiar por profundidad", "Activa los filtros de profundidad: profundidad del objeto,\n"
                       "salto en el borde y límite lejano.", 0, 1),
    "surface_depth_thickness": ("profundidad del objeto", "Conserva los splats hasta esta proporción de profundidad detrás\n"
                                "de la superficie del frente; borra las capas ocultas de atrás.", 1.01, 3),
    "far_clip": ("límite lejano", "Borra los splats más lejos que este múltiplo de la profundidad media del objeto.", 1.05, 10),
    "max_splat_size": ("tamaño máximo", "Borra los splats más grandes que este múltiplo del tamaño medio en pantalla.", 0.2, 10),
    "depth_edge_inpaint": ("radio del borde (px)", "Radio para estimar la superficie del frente cerca del borde del matte.", 0, 20),
    "depth_jump_threshold": ("salto en el borde", "Salto de profundidad relativo que, en el borde del matte, se toma como un corte:\n"
                             "esos splats se borran. También corta caras de la malla proxy.", 0, 1),
    "max_anisotropy": ("estiramiento máximo", "Limita cuánto se puede alargar un splat. Quita las 'cortinas' estiradas en los bordes.", 1.1, 15),
    "edge_color_decontaminate": ("limpiar color del borde", "Pasadas de relleno de color en el borde para quitar el color del fondo que se cuela.", 0, 12),
    "grazing_cos_clip": ("quitar los de canto", "Borra los splats del borde que se ven casi de canto\n"
                         "(coseno con el rayo de vista bajo este valor).", 0, 0.6),
}
_busy = set()  # Groups con una corrida en curso


def _cmd(fn):
    return "import sharp_splat.node as n; n.%s(nuke.thisNode())" % fn


def _job(g):
    v = g["sharp_job"].value()
    # base64: un String_Knob evalua TCL y un JSON con { } [ ] se rompe al reabrir el .nk
    return json.loads(base64.b64decode(v)) if v else {}


def _save_job(g, job):
    g["sharp_job"].setValue(base64.b64encode(json.dumps(job).encode()).decode())


def _status(g, text):
    k = g.knobs().get("sharp_status") or g.knobs().get("sharp_proxy_info")  # o un GeoReference con proxy
    if k is not None:
        k.setValue("<span style='color:%s'>%s</span>" % (GREEN, text))


# --- creacion ---------------------------------------------------------------------------------

def _add_knobs(g):
    """Panel en el orden del flujo: qué generar (con lo que depende de modo y mundo justo debajo), lente, Generar,
    ajustes, recortar, card, sacar y archivos. _ui() muestra, oculta o apaga según modo y mundo."""
    def add(k, newline=True, tip=None):
        if newline:
            k.setFlag(nuke.STARTLINE)
        if tip:
            k.setTooltip(tip)
        g.addKnob(k)
        return k

    def param(name, newline=True):  # un ajuste de SharpHDR_Predict (el nombre interno sigue siendo el de SHARP-HDR)
        default = dict(core.SETTINGS)[name]
        label, tip, lo, hi = PARAMS[name]
        cls = nuke.Boolean_Knob if isinstance(default, bool) else nuke.Int_Knob if isinstance(default, int) else nuke.Double_Knob
        k = add(cls("sharp_" + name, label), newline, tip)
        if cls is nuke.Double_Knob:
            k.setRange(lo, hi)
        k.setValue(default)
        return k

    def group(name, label, closed):
        g.addKnob(nuke.Tab_Knob(name, label, nuke.TABBEGINCLOSEDGROUP if closed else nuke.TABBEGINGROUP))

    def end(name):
        g.addKnob(nuke.Tab_Knob(name + "_end", None, nuke.TABENDGROUP))

    g.addKnob(nuke.Tab_Knob("sharp_tab", "SHARP"))
    add(nuke.Text_Knob("sharp_header", "",
                       "<span style='font-size:15pt; color:%s'><b>SHARP</b></span>"
                       "<span style='font-size:15pt; color:%s'> Splat</span>"
                       "<span style='color:#888'>&nbsp;&nbsp;v%s</span><br>"
                       "<span style='color:#aaa'>un cuadro del plate &rarr; Gaussian splats HDR en metros</span>"
                       % (GREEN, AMBER, __version__)))
    add(nuke.Text_Knob("sharp_status", "estado", "sin generar"),
        tip="Versión generada, cuánto tardó y cómo quedó la escena (nivelación o escala del matchmove).")
    add(nuke.Text_Knob("sharp_div0", ""))

    # qué generar
    add(nuke.Int_Knob("sharp_frame", "cuadro"), tip="Cuadro del plate que SHARP convierte en splats.")
    g["sharp_frame"].setValue(nuke.frame())
    add(nuke.PyScript_Knob("sharp_frame_now", "usar el actual",
                           "nuke.thisNode()['sharp_frame'].setValue(nuke.frame())"), newline=False,
        tip="Pone el cuadro en que está el timeline.")
    add(nuke.Radio_Knob("sharp_mode", "modo", core.MODES),
        tip="Escena completa: todo el cuadro.\n"
            "Aislar objeto: solo lo que está dentro del alpha del plate; sus ajustes aparecen debajo.")
    for name in ISO_MAIN:
        param(name)
    group("sharp_grp_iso", "más ajustes del aislado", closed=True)
    for name in ISO_MORE:
        param(name)
    end("sharp_grp_iso")
    param("export_proxy_obj").setLabel("malla proxy")
    param("proxy_grid_res", newline=False)
    add(nuke.Radio_Knob("sharp_world", "mundo", WORLDS),
        tip="splat: busca el piso de SHARP y lo deja en Y=0, con el origen bajo la cámara.\n"
            "matchmove: el render usa la cámara del track conectada en 'cam' (tal cual, sin emparentarla a nada).\n"
            "La escala sale de la nube de puntos conectada en 'puntos' (PointCloudGenerator, ReadGeo o\n"
            "cualquier nodo 3D); sin puntos, del piso (el track tiene que tener el piso en Y=0).\n"
            "El focal y el ancho de sensor se toman de esa cámara. El plate tiene que entrar sin distorsión.")
    add(nuke.Boolean_Knob("sharp_to_splat", "llevar el track al splat"),
        tip="Desmarcado: la escena va al mundo del track.\n"
            "Marcado: la escena queda nivelada y en metros (nivelar piso, altura, girar, mover) y el track\n"
            "viene a ella. El render no cambia; cambia el mundo de lo que sacas con Crear.\n"
            "Crear > Track en el mundo del splat entrega la cámara y los puntos ya colgados de un Axis que\n"
            "sigue a estos controles.")
    k = add(nuke.Double_Knob("sharp_mm_scale", "escala ×"),
            tip="Multiplica la escala calculada. Escala desde la cámara: en el cuadro generado la imagen\n"
                "no cambia, cambia el parallax en el resto del plano.")
    k.setRange(0.5, 2)
    k.setValue(1)
    add(nuke.Boolean_Knob("sharp_depth_fix", "ajustar profundidad a los puntos"),
        tip="Con puntos del track en 'puntos': corrige la profundidad de SHARP por zonas para que calce con ellos\n"
            "(mueve cada splat a lo largo de su rayo: en el cuadro generado la imagen no cambia, mejora el\n"
            "parallax en el resto del plano y al juntar varios). Usa una copia del PLY; el original no se toca.")
    g["sharp_depth_fix"].setValue(True)
    add(nuke.Boolean_Knob("sharp_orient_on", "nivelar piso"),
        tip="Busca el piso bajo la cámara y lo deja horizontal en Y=0, con el origen bajo la cámara.\n"
            "El render desde la cámara de SHARP no cambia.")
    g["sharp_orient_on"].setValue(True)
    k = add(nuke.Double_Knob("sharp_cam_height", "altura cámara (m)"),
            tip="Escala la escena para que la cámara quede a esta altura del piso.\n"
                "0 = la escala de SHARP, que ya es métrica si el focal y el ancho de sensor son los reales.")
    k.setRange(0, 3)
    add(nuke.XYZ_Knob("sharp_adj_rot", "girar escena (°)"),
        tip="Se suma a la nivelación: X corrige el tilt, Z el roll e Y gira la escena\n"
            "sobre el eje vertical (por ejemplo, para alinear una calle con Z).")
    add(nuke.XYZ_Knob("sharp_adj_pos", "mover escena (m)"),
        tip="Se suma a la posición de la escena. Y sube o baja el piso.")

    # lente
    add(nuke.Text_Knob("sharp_div1", ""))
    k = add(nuke.Double_Knob("sharp_focal", "focal (mm)"),
            tip="Focal del lente con que se filmó. Junto con el ancho del sensor define el campo de visión:\n"
                "si está mal, la escena sale deformada y con la escala equivocada.\n"
                "Con mundo matchmove se toma de la cámara del track.")
    k.setRange(0, 100)
    k = add(nuke.Double_Knob("sharp_filmback", "ancho sensor (mm)"),
            tip="Ancho del sensor que corresponde al cuadro completo de la imagen (filmback).\n"
                "Si se grabó con recorte, es el ancho del área grabada, no el del sensor entero.")
    k.setRange(0, 50)
    add(nuke.Text_Knob("sharp_meta", "metadata", "-"),
        tip="De dónde salió el lente y qué falta escribir a mano.")
    add(nuke.PyScript_Knob("sharp_read_meta", "Leer metadata", _cmd("fill_lens_force")),
        tip="Vuelve a llenar focal y ancho de sensor con la metadata del plate (pisa lo escrito).")
    add(nuke.PyScript_Knob("sharp_generate", "<span style='color:%s'><b>&#9654; Generar</b></span>" % GREEN, _cmd("generate")),
        tip="Corre SHARP en ComfyUI y rearma la escena.\n"
            "Si ComfyUI está cerrado, lo abre sin ventana (cerca de un minuto) y lo cierra al cerrar Nuke.\n"
            "Después de cambiar cualquier ajuste de SHARP hay que volver a Generar.")

    group("sharp_grp_opacity", "ajustes de los splats", closed=True)
    for name in ("opacity", "thickness", "sharpness"):
        param(name)
    end("sharp_grp_opacity")

    group("sharp_grp_crop", "recortar y matte", closed=False)
    add(nuke.Boolean_Knob("sharp_crop_on", "recortar"),
        tip="Borra los splats fuera de la caja o de la forma (por ejemplo, los que SHARP manda al infinito en luces\n"
            "quemadas o cielo). La primera vez, la caja se ajusta sola a la escena.")
    add(nuke.Radio_Knob("sharp_crop_with", "con", ["caja", "forma"]), newline=False,
        tip="caja: la de abajo.\nforma: la FieldShape conectada a la entrada 'forma' (esfera, cilindro, cono, cápsula...),\n"
            "que se mueve en el viewer 3D. Va en el mismo mundo que la caja.")
    add(nuke.Box3_Knob("sharp_crop_box", "caja (m)"),
        tip="Mínimo y máximo en X, Y, Z, en el mundo de la escena (nivelado o el del track).")
    g["sharp_crop_box"].setValue([0] * 6)
    add(nuke.PyScript_Knob("sharp_crop_fit", "ajustar a la escena", _cmd("fit_crop")),
        tip="Pone la caja alrededor de los splats que están a menos de 3 veces la distancia mediana a la cámara.")
    add(nuke.Text_Knob("sharp_crop_info", "", "sin recortar"), newline=False)
    add(nuke.Boolean_Knob("sharp_matte_on", "matte de la forma en el alpha"),
        tip="El alpha de la salida pasa a ser el matte de lo que encierra la FieldShape de la entrada 'forma',\n"
            "visto por la misma cámara que el render: con la oclusión de la escena y bordes suaves.\n"
            "Se rehace solo al mover la forma (se lee en el cuadro actual).")
    add(nuke.Text_Knob("sharp_matte_info", "", ""), newline=False)
    end("sharp_grp_crop")

    group("sharp_grp_card", "card sobre una superficie", closed=False)
    add(nuke.Text_Knob("sharp_card_help", "",
                       "<span style='color:#aaa'>Aprieta Nueva card y arrastra el punto en el viewer sobre una superficie<br>"
                       "del plate (pared, piso, letrero): la card se pega a ella. La grilla muestra dónde queda.</span>"))
    add(nuke.XY_Knob("sharp_pick", "punto"),
        tip="Píxel del plate donde se pega la card. Se arrastra en el viewer con el panel abierto.")
    k = add(nuke.Double_Knob("sharp_card_radius", "radio de lectura (px)"),
            tip="Alrededor del punto, de dónde se lee la superficie para orientar la card.\n"
                "Más grande = más estable; más chico = sigue superficies pequeñas.")
    k.setRange(20, 600)
    k.setValue(120)
    add(nuke.WH_Knob("sharp_card_size", "tamaño (m)"), tip="Ancho y alto de la card, en metros.")
    g["sharp_card_size"].setValue([1, 1])
    k = add(nuke.Double_Knob("sharp_card_spin", "girar en el plano (°)"),
            tip="Gira la card sobre su superficie. En 0, en una pared el borde de abajo queda horizontal.")
    k.setRange(-180, 180)
    add(nuke.Boolean_Knob("sharp_card_upright", "enderezar"),
        tip="Paredes verticales y pisos horizontales exactos: quita el cabeceo que deja el ruido de profundidad.\n"
            "Desmárcalo para superficies inclinadas, como la carrocería de un auto.")
    g["sharp_card_upright"].setValue(True)
    add(nuke.Boolean_Knob("sharp_card_grid", "ver grilla"), newline=False,
        tip="Dibuja la card viva como una grilla sobre la salida del nodo. Con mundo matchmove, solo en el cuadro generado.")
    g["sharp_card_grid"].setValue(True)
    add(nuke.PyScript_Knob("sharp_card", "<span style='color:%s'><b>Nueva card</b></span>" % AMBER, _cmd("create_card")),
        newline=False,
        tip="Crea afuera un GeoCard pegado a la superficie bajo el punto, con un tamaño inicial según el radio.\n"
            "La última card creada sigue al punto; con otra Nueva card, la anterior queda fija.")
    end("sharp_grp_card")

    group("sharp_grp_meas", "medidas del set", closed=True)
    add(nuke.Text_Knob("sharp_meas_help", "",
                       "<span style='color:#aaa'>Arrastra A y B en el viewer a dos puntos que mediste en el set (dos esquinas,<br>"
                       "los extremos de un objeto) y escribe la medida: abajo sale cuánto mide en la escena.</span>"))
    add(nuke.XY_Knob("sharp_meas_a", "punto A"), tip="Un extremo de la medida, en píxeles del plate. Se arrastra en el viewer.")
    add(nuke.XY_Knob("sharp_meas_b", "punto B"), tip="El otro extremo de la medida.")
    k = add(nuke.Double_Knob("sharp_meas_len", "medida real (m)"),
            tip="La distancia entre A y B medida en el set. En 0 solo se ve cuánto mide en la escena.")
    k.setRange(0, 10)
    add(nuke.Text_Knob("sharp_meas_info", "en la escena", "-"),
        tip="Cuánto mide A-B sobre los splats y cuántas veces cabe en la medida real.\n"
            "Cada extremo se lee en la superficie bajo el punto, en la capa de adelante.")
    add(nuke.PyScript_Knob("sharp_meas_fix", "fijar escala", _cmd("fix_scale")),
        tip="Cambia la altura de la cámara para que A-B mida la medida real (la escala va desde la cámara:\n"
            "el render no cambia). Con mundo matchmove la escala la pone el track: ahí solo se comprueba.")
    end("sharp_grp_meas")

    add(nuke.Enumeration_Knob("sharp_export_what", "sacar", EXPORTS),
        tip="Crea afuera copias en el mundo de la escena. Siguen a la escena: si después cambias nivelar piso,\n"
            "altura, girar, mover, escala × o el mundo, el nodo las mueve junto (salvo lo que animes o enlaces tú).\n"
            "La cámara se puede animar y conectar a la entrada 'cam' para ver la escena desde otro lado.")
    add(nuke.PyScript_Knob("sharp_export", "<span style='color:%s'><b>Crear</b></span>" % AMBER, _cmd("export")), newline=False,
        tip="Crea lo elegido en 'sacar', a la derecha del nodo.")
    add(nuke.Boolean_Knob("sharp_export_rec709", "splats en Rec.709 (previs)"),
        tip="Los splats que salen usan una copia del PLY con el color en Rec.709 de pantalla, para verlos\n"
            "en el viewer 3D como en el monitor. Solo previs: ese color ya no es lineal y no sirve para render.")

    group("sharp_grp_files", "archivos", closed=True)
    add(nuke.File_Knob("sharp_dir", "carpeta"),
        tip="Dónde quedan los splats, la malla proxy y la cámara de cada Generar (solo lo que usa el nodo;\n"
            "lo demás de SHARP se borra al terminar). Vacía = output de ComfyUI\\sharp_splat\\<nombre del script>.\n"
            "Fuera de las carpetas que se suben solas a la nube: cada versión pesa unos 65 MB o más.")
    add(nuke.Text_Knob("sharp_dir_info", "", "sin versiones"),
        tip="Cuántas versiones de este nodo hay en disco y cuánto pesan (con las copias recortadas).")
    add(nuke.PyScript_Knob("sharp_clean", "limpiar", _cmd("clean")), newline=False,
        tip="Borra las versiones viejas de este nodo que ningún nodo del script usa (pregunta antes y dice\n"
            "cuánto libera). Conserva la actual y las que usan nodos sacados con Crear.")
    end("sharp_grp_files")

    hidden = nuke.String_Knob("sharp_job", "")
    hidden.setFlag(nuke.INVISIBLE)
    g.addKnob(hidden)
    missing = {n for n, _ in core.SETTINGS} - {k[6:] for k in g.knobs() if k.startswith("sharp_")}
    assert not missing, "faltan en el panel: %s" % missing


def _ui(g):
    """Muestra lo que corresponde al modo y al mundo; en matchmove el lente viene del track y queda apagado."""
    knobs = g.knobs()
    iso = "sharp_mode" in knobs and g["sharp_mode"].value().startswith("Aislar")
    mm, track = _matchmove(g), _uses_track(g)
    show = {k: iso for k in ["sharp_" + n for n in ISO_MAIN + ISO_MORE] + ["sharp_grp_iso", "sharp_grp_iso_end"]}
    show["sharp_mm_scale"] = show["sharp_to_splat"] = show["sharp_depth_fix"] = track
    show.update({k: not mm for k in ("sharp_orient_on", "sharp_cam_height", "sharp_adj_rot", "sharp_adj_pos")})
    for k, v in show.items():
        if k in knobs:
            knobs[k].setVisible(v)
    for k in ("sharp_focal", "sharp_filmback", "sharp_read_meta"):
        if k in knobs:
            knobs[k].setEnabled(not track)
    if "sharp_meas_fix" in knobs:
        knobs["sharp_meas_fix"].setEnabled(not mm)


def create(src=None, show=True):
    """Menu Nodes > 3D > SHARP Splat. Se conecta al nodo seleccionado (o a src)."""
    sel = [src] if src is not None else nuke.selectedNodes()
    g = nuke.nodes.Group()
    g.setName("SHARP_Splat1", uncollide=True)
    with g:
        nuke.nodes.Input(name="plate")  # Input 0
        nuke.nodes.Input(name="cam")    # Input 1
        nuke.nodes.Input(name="puntos")  # Input 2
        nuke.nodes.Input(name="forma")  # Input 3: una FieldShape para recortar o para el matte
        nuke.nodes.Output(name="Output1")
    _add_knobs(g)
    g["knobChanged"].setValue("import sharp_splat.node as n; n.knob_changed()")
    g["tile_color"].setValue(0x3A5A40FF)
    _ui(g)
    if sel:
        g.setInput(0, sel[-1])
        g.setXYpos(sel[-1].xpos(), sel[-1].ypos() + 120)
        fill_lens(g)
        _default_pick(g)
    for n in nuke.selectedNodes():
        n.setSelected(False)
    g.setSelected(True)
    if show:
        g.showControlPanel()
    return g


def knob_changed():
    g, k = nuke.thisNode(), nuke.thisKnob()
    try:
        if k.name() in ("showPanel", "sharp_mode", "sharp_world", "sharp_to_splat"):
            _ui(g)
        if k.name() == "inputChange":
            _wire_cam(g)
            fill_lens(g)
            if _uses_track(g) and _job(g).get("ply"):
                _later(g, orient, 0.1)  # cambió la cámara o los puntos; lee la nube con WriteGeo: fuera del callback
            elif _uses_shape(g):
                _crop_later(g)  # cambió la forma
        elif k.name() in ("sharp_orient_on", "sharp_world", "sharp_to_splat", "sharp_depth_fix") and _job(g).get("ply"):
            fill_lens(g)
            _later(g, orient, 0.1)
        elif k.name() == "sharp_world" or (k.name() == "sharp_frame" and _uses_track(g)):
            fill_lens(g)
        elif k.name() in ("sharp_cam_height", "sharp_adj_rot", "sharp_adj_pos", "sharp_mm_scale"):
            apply_orient(g, crop=False)
            _crop_later(g)
        elif k.name() in ("sharp_crop_on", "sharp_crop_box", "sharp_crop_with", "sharp_matte_on"):
            _crop_later(g)
        elif k.name() in CARD_KNOBS and _job(g).get("card"):
            update_card(g)
        elif k.name() in MEAS_KNOBS:
            update_measure(g)
    except ValueError:
        pass  # llega con el nodo muriendo al cerrar el script
    except Exception as exc:
        _status(g, "error: %s" % exc)


# --- lente ------------------------------------------------------------------------------------

def _through(n, knob):
    """El nodo que de verdad tiene ese knob, saltando Dots, NoOps, Stamps y similares hacia arriba."""
    seen = 0
    while n is not None and knob not in n.knobs() and seen < 50:
        n, seen = n.input(0), seen + 1
    return n


def _uses_track(g):
    """La entrada 'cam' es un camera track ('splat + track': el tercer mundo de los nodos de la 0.11)."""
    return "sharp_world" in g.knobs() and g["sharp_world"].value().startswith(("matchmove", "splat + track"))


def _splat_track(g):
    """El splat manda: la escena queda nivelada y en metros, y el track viene a ella."""
    k = g.knobs()
    return _uses_track(g) and (g["sharp_world"].value().startswith("splat + track")
                               or ("sharp_to_splat" in k and bool(k["sharp_to_splat"].value())))


def _matchmove(g):
    """El track manda: el splat va al mundo del track."""
    return _uses_track(g) and not _splat_track(g)


def _ply(g, job):
    """El PLY que usa la escena: la copia con la profundidad ajustada al track, si la hay, o el de SHARP."""
    fix = (job.get("track") or {}).get("ply_fix")
    return fix if fix and _uses_track(g) and os.path.isfile(fix) else job["ply"]


def _track_axis(g):
    name = _job(g).get("track_axis")
    with nuke.root():
        return nuke.toNode(name) if name else None


def _render_with_cam(g):
    """¿El SplatRender usa la entrada 'cam'? Con el track llevado al splat, solo si el track calzó."""
    return g.input(1) is not None and (not _splat_track(g) or bool(_job(g).get("track")))


def fill_lens(g, force=False):
    """Focal y filmback desde la metadata del plate; solo pisa lo que este en 0, salvo con force.
    En el mundo matchmove, siempre desde la cámara del track en el cuadro elegido: SHARP tiene que ver el mismo lente."""
    cam = _through(g.input(1), "haperture")
    if _uses_track(g) and cam is not None and "focal" in cam.knobs():
        f = g["sharp_frame"].value()
        g["sharp_focal"].setValue(round(cam["focal"].valueAt(f), 4))
        g["sharp_filmback"].setValue(round(cam["haperture"].valueAt(f), 4))
        g["sharp_meta"].setValue("lente de %s en el cuadro %d" % (cam.name(), f))
        return
    src = g.input(0)
    if src is None:
        return
    focal, fb, note = core.lens_from_metadata(src.metadata(), src.width(), src.height())
    missing = [label for v, label in ((focal, "focal"), (fb, "filmback")) if not v]
    _status_meta = note + (" | falta: %s" % ", ".join(missing) if missing else "")
    g["sharp_meta"].setValue(_status_meta)
    for knob, v in (("sharp_focal", focal), ("sharp_filmback", fb)):
        if v and (force or not g[knob].value()):
            g[knob].setValue(round(v, 3))


def fill_lens_force(g):
    fill_lens(g, force=True)


# --- generar ----------------------------------------------------------------------------------

def _job_dir(g, frame):
    """Carpeta temporal para el cuadro exportado: se borra al terminar Generar."""
    d = os.path.join(tempfile.gettempdir(), "sharp_splat", "%s_f%04d_%s" % (g.name(), frame, time.strftime("%Y%m%d_%H%M%S")))
    os.makedirs(d)
    return d.replace("\\", "/")


def _out_dir(g):
    """Hilo principal. (carpeta del knob, o None = output de ComfyUI/sharp_splat/<script>; nombre del script)."""
    v = g["sharp_dir"].value().strip().replace("\\", "/") if "sharp_dir" in g.knobs() else ""
    script = nuke.root().name()
    return v.rstrip("/") or None, os.path.splitext(os.path.basename(script))[0] if script and script != "Root" else "sin_guardar"


def _stems(job):
    """Raíces de las versiones que generó este nodo (la actual al final)."""
    stems = list(job.get("stems", []))
    if job.get("ply") and not stems:  # nodos de antes de la 0.11: solo se conoce la actual
        stems = [job["ply"][:-len("_nuke.ply")] if job["ply"].endswith("_nuke.ply") else os.path.splitext(job["ply"])[0]]
    return stems


def dir_info(g):
    stems = [st for st in _stems(_job(g)) if core.version_files(st)]
    mb = sum(os.path.getsize(f) for st in stems for f in core.version_files(st)) / 1048576.0
    if "sharp_dir_info" in g.knobs():
        g["sharp_dir_info"].setValue("%d %s, %.0f MB" % (len(stems), "versión" if len(stems) == 1 else "versiones", mb)
                                     if stems else "sin versiones")


def clean(g, confirm=True):
    """Botón limpiar. Borra las versiones viejas de este nodo que ningún GeoReference ni ReadGeo del script usa."""
    job = _job(g)
    stems = _stems(job)
    used = [n[k].value() for n in nuke.allNodes(recurseGroups=True) for k in ("file_path", "file")
            if n.Class() in ("GeoReference", "ReadGeo2") and k in n.knobs()]
    old = [st for st in stems[:-1] if core.version_files(st) and not any(u.startswith(st) for u in used)]
    if not old:
        if confirm:
            nuke.message("No hay versiones viejas sin usar.")
        return 0
    files = [f for st in old for f in core.version_files(st)]
    mb = sum(os.path.getsize(f) for f in files) / 1048576.0
    if confirm and not nuke.ask("¿Borrar %d %s de %s (%.0f MB)?\n"
                                "Se conservan la actual y las que usan nodos sacados con Crear."
                                % (len(old), "versión vieja" if len(old) == 1 else "versiones viejas", g.name(), mb)):
        return 0
    for f in files:
        try:
            os.remove(f)
        except OSError:
            pass  # abierto en Nuke: queda para la próxima
    job["stems"] = [st for st in stems if st not in old or core.version_files(st)]
    _save_job(g, job)
    dir_info(g)
    return len(old)


def _export_frame(src, frame, folder):
    """Hilo principal. rgba del plate en el cuadro, en el working space (raw)."""
    exr = folder + "/plate_f%04d.exr" % frame
    with nuke.root():
        # al formato: un undistort deja overscan en el bbox, el EXR lo guarda y SHARP vería un cuadro más ancho
        crop = nuke.nodes.Crop()
        crop["box"].setValue([0, 0, src.width(), src.height()])
        crop.setInput(0, src)
        w = nuke.nodes.Write(file=exr, file_type="exr", raw=True, channels="rgba")
        w.setInput(0, crop)
        try:
            nuke.execute(w, frame, frame)
        finally:
            nuke.delete(w)
            nuke.delete(crop)
    return exr


def generate(g, then=None):
    """Hilo principal (botón). Exporta el cuadro, corre SHARP en otro hilo y rearma el interior.
    then: se llama en el hilo principal al terminar, haya salido bien o no (para encadenar varios)."""
    if g.name() in _busy:
        nuke.message("%s ya está generando." % g.name())
        return
    src = g.input(0)
    if src is None:
        nuke.message("Conecta la imagen a la entrada 'plate'.")
        return
    if _uses_track(g):
        if g.input(1) is None:
            nuke.message("Con un mundo que usa el track, conecta la cámara del track en la entrada 'cam'.")
            return
        fill_lens(g)
    focal, filmback = g["sharp_focal"].value(), g["sharp_filmback"].value()
    if focal <= 0 or filmback <= 0:
        nuke.message("Falta el focal o el filmback.\n'Leer metadata' los llena si vienen en el plate.")
        return
    isolation = g["sharp_mode"].value().startswith("Aislar")
    if isolation and "rgba.alpha" not in src.channels():
        nuke.message("Para aislar, el plate tiene que traer alpha.")
        return
    frame = int(g["sharp_frame"].value())
    opts = {n: (bool if isinstance(d, bool) else type(d))(g["sharp_" + n].value()) for n, d in core.SETTINGS}
    exr = _export_frame(src, frame, _job_dir(g, frame))
    root = nuke.root()
    colorspace = root["workingSpaceLUT"].value() if "workingSpaceLUT" in root.knobs() else "linear"
    job = _job(g)
    version = job.get("version", 0) + 1
    prefix = "sharp_%s_f%04d_v%03d" % (g.name(), frame, version)
    dest, script = _out_dir(g)
    sfocal = core.equiv_focal(focal, filmback, src.width(), src.height())  # lo que SHARP entiende por focal
    _status(g, "v%03d: calculando..." % version)
    _busy.add(g.name())
    t0 = time.time()

    def work():
        task = nuke.ProgressTask("SHARP Splat")

        def progress(frac, msg):
            task.setProgress(int(frac * 100))
            task.setMessage(msg)

        try:
            paths = core.generate(exr, isolation, sfocal, filmback, prefix, colorspace, opts, progress)
            progress(1.0, "Armando la escena...")
            out = dest or "%s/sharp_splat/%s" % (os.path.dirname(paths["ply"]), script)
            paths, stem = core.keep_outputs(paths, out)
            job.pop("exr", None)
            job.update(version=version, frame=frame, ply=paths["ply"], obj=paths.get("obj", ""),
                       stems=_stems(job) + [stem], status="v%03d (%.0f s)" % (version, time.time() - t0))
            nuke.executeInMainThread(_build, args=(g, paths["nk"], job))
        except Exception as exc:
            nuke.executeInMainThread(_fail, args=(g, version, str(exc)))
        finally:
            _busy.discard(g.name())
            shutil.rmtree(os.path.dirname(exr), ignore_errors=True)
            del task
            if then:
                nuke.executeInMainThread(then)  # en cola detrás de _build/_fail: corre cuando ya terminaron

    threading.Thread(target=work, daemon=True).start()


def _fail(g, version, msg):
    _status(g, "v%03d falló" % version)
    nuke.message("SHARP Splat falló:\n%s" % msg)


def _link(node, ax):
    node["rot_order"].setValue("ZXY")
    node["xform_order"].setValue("SRT")
    for k in ("translate", "rotate"):
        for i, c in enumerate("xyz"):
            node[k].setExpression("%s.%s.%s" % (ax.name(), k, c), i)
    node["uniform_scale"].setExpression("%s.uniform_scale" % ax.name())


def _build(g, nk, job):
    """Hilo principal. Rearma el interior con el .nk que escribio SHARP-HDR."""
    with g:
        for n in nuke.allNodes():
            if n.name() not in KEEP:
                nuke.delete(n)
        plate, out = nuke.toNode("plate"), nuke.toNode("Output1")
        before = set(nuke.allNodes())
        nuke.nodePaste(nk)
        new = [n for n in nuke.allNodes() if n not in before]
        cam = next(n for n in new if n.Class() == "Camera3")
        geo = next(n for n in new if n.Class() == "GeoReference")
        dot = next(n for n in new if n.Class() == "Dot" and "Splat Source" in n["label"].value())
        proxy = next((n for n in new if n.Class() == "ReadGeo2"), None)

        hold = nuke.nodes.FrameHold(first_frame=job["frame"])
        hold.setInput(0, plate)
        dot.setInput(0, hold)
        # negro con el formato del plate: sin input 0 el SplatRender usaria el formato del proyecto
        bg = nuke.nodes.Multiply(channels="rgba", value=0, label="bg")
        bg.setInput(0, hold)
        ax = nuke.nodes.Axis3(name="SHARP_mundo")
        ax["rot_order"].setValue("ZXY")
        ax["xform_order"].setValue("SRT")
        cam.setInput(0, ax)  # input 0 de Camera3 = padre (con el 1 el render queda negro)
        gt = nuke.nodes.GeoTransform(name="SHARP_mundo_splats")
        gt.setInput(0, geo)
        _link(gt, ax)
        if proxy:
            tg = nuke.nodes.TransformGeo(name="SHARP_mundo_proxy")
            tg.setInput(0, proxy)
            _link(tg, ax)
        sr = nuke.nodes.SplatRender(name="SplatRender")
        sr.setInput(0, bg)
        sr.setInput(1, cam)
        sr.setInput(2, gt)
        # grilla de la card viva: textura llevada en 2D a las esquinas proyectadas (un plano en perspectiva
        # es un corner pin exacto). La Card2 + ScanlineRender clásica no dibujaba nada en 17.1.
        tex = nuke.nodes.Constant(channels="rgba", format="square_1K")
        grid = nuke.nodes.Grid(number=8, size=6)
        grid["color"].setValue([0.95, 0.6, 0.25, 1])  # como argumento al crear el nodo, Nuke lo ignora
        grid.setInput(0, tex)
        pin = nuke.nodes.CornerPin2D(name="SHARP_card_grilla", disable=True)
        for i, xy in enumerate(((0, 0), (1024, 0), (1024, 1024), (0, 1024)), 1):
            pin["from%d" % i].setValue(list(xy))
        pin.setInput(0, grid)
        mrg = nuke.nodes.Merge2(name="SHARP_grilla_over", mix=0.8)
        mrg.setInput(0, sr)
        mrg.setInput(1, pin)
        mrg["disable"].setExpression("!parent.sharp_card_grid || SHARP_card_grilla.disable")
        out.setInput(0, mrg)
        for n in nuke.allNodes():
            nuke.autoplace(n)
    job["cam"] = cam.name()
    _save_job(g, job)
    dir_info(g)
    _wire_cam(g)
    _default_pick(g)
    orient(g)
    _fixed_grids(g)


def _default_pick(g):
    """El punto de la card empieza en el centro del plate y A y B a los lados, solo si siguen en 0."""
    if g.input(0) is None:
        return
    W, H = g.input(0).width(), g.input(0).height()
    for k, x in (("sharp_pick", 0.5), ("sharp_meas_a", 0.4), ("sharp_meas_b", 0.6)):
        if k in g.knobs() and not any(g[k].value()):  # XY_Knob.value() es una tupla: == [0, 0] nunca daba
            g[k].setValue([W * x, H / 2.0])


def create_card(g):
    """Botón Nueva card. Crea un GeoCard afuera, lo deja como la card que sigue al punto y le da un
    tamaño inicial que cubre el radio de lectura."""
    job = _job(g)
    if not job.get("cam"):
        nuke.message("Primero aprieta Generar.")
        return None
    with nuke.root():
        c = nuke.nodes.GeoCard()
        c.setName("%s_card1" % g.name(), uncollide=True)
        c["image_aspect"].setValue(False)  # card de 1 x 1: el tamaño va en scaling
        c["rot_order"].setValue("ZXY")
        c.setXYpos(g.xpos() + 200, g.ypos() + 60)
    job["card"] = c.name()
    _save_job(g, job)
    fit = update_card(g, quiet=False)
    if not fit:
        nuke.delete(c)
        job.pop("card")
        _save_job(g, job)
        return None
    side = 2 * g["sharp_card_radius"].value() * fit["distance"] / fit["f_px"]
    g["sharp_card_size"].setValue([side, side])
    update_card(g)  # en la GUI el knobChanged ya lo hizo; sin GUI hace falta
    _follow_add(g, [c])  # la viva la rehace update_card; cuando queda fija, sigue al mundo
    _fixed_grids(g)
    return c


def _fixed_grids(g):
    """Grillas de las cards fijas (las de Nueva card que ya no siguen al punto): un CornerPin por card, con las
    esquinas del GeoCard vistas por la cámara de SHARP. Se rehacen al crear una card y al Generar.
    shortcut: no siguen si después mueves la card fija a mano; se actualizan con la próxima Nueva card."""
    import numpy as np
    job = _job(g)
    with nuke.root():
        cards = [n for n in nuke.allNodes("GeoCard")
                 if re.match(re.escape(g.name()) + r"_card\d+$", n.name()) and n.name() != job.get("card")]
    with g:
        cam, ax = nuke.toNode(job.get("cam", "")), nuke.toNode("SHARP_mundo")
        grid, mrg = nuke.toNode("SHARP_card_grilla"), nuke.toNode("SHARP_grilla_over")
        if None in (cam, ax, grid, mrg) or grid.Class() != "CornerPin2D" or g.input(0) is None:
            return
        for n in nuke.allNodes("CornerPin2D"):
            if n.name().startswith("SHARP_card_fija"):
                nuke.delete(n)
        W, H = g.input(0).width(), g.input(0).height()
        f_px = cam["focal"].value() / cam["haperture"].value() * W
        R, T = core.rot_zxy(*ax["rotate"].value()), np.array(ax["translate"].value())
        for i, c in enumerate(cards):
            Rc, ctr, (w, h, _) = core.rot_zxy(*c["rotate"].value()), np.array(c["translate"].value()), c["scaling"].value()
            corners = [R.T @ (ctr + Rc @ np.array([sx * w / 2, sy * h / 2, 0]) - T) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            if not all(d[2] < 0 for d in corners):
                continue
            pin = nuke.nodes.CornerPin2D(name="SHARP_card_fija%d" % (i + 1))
            for j, d in enumerate(corners, 1):
                pin["from%d" % j].setValue(grid["from%d" % j].value())
                pin["to%d" % j].setValue([W / 2.0 + f_px * d[0] / -d[2], H / 2.0 + f_px * d[1] / -d[2]])
            pin.setInput(0, grid.input(0))
            mrg.setInput(3 + i, pin)  # A2, A3...: la 2 es la máscara


_proj_cache = {}  # (ply, f_px, W, H) -> splats proyectados por la cámara de SHARP (fija por corrida)


def _projected(ply, f_px, W, H):
    key = (ply, f_px, W, H)
    if key not in _proj_cache:
        import numpy as np
        P, op = core.read_ply(ply)
        P = P[(op > 0) & (P[:, 2] < -1e-3)]
        u = W / 2.0 + f_px * P[:, 0] / -P[:, 2]
        v = H / 2.0 + f_px * P[:, 1] / -P[:, 2]
        on = (u >= 0) & (u < W) & (v >= 0) & (v < H)
        _proj_cache.clear()  # shortcut: solo el último PLY en memoria (~30 MB); con varios nodos alternados se relee
        _proj_cache[key] = (u[on], v[on], P[on])
    return _proj_cache[key]


def _fit_at(g, job, cam, pick, r, R, s, T, spin=0.0, upright=True):
    """core.card_at_point con los splats que la cámara de SHARP ve a menos de r px de pick (píxel del plate),
    llevados al mundo (R, s, T)."""
    import numpy as np
    W, H = g.input(0).width(), g.input(0).height()
    f_px = cam["focal"].value() / cam["haperture"].value() * W
    u, v, P = _projected(_ply(g, job), f_px, W, H)
    px, py = pick
    idx = np.flatnonzero((np.abs(u - px) < r) & (np.abs(v - py) < r))
    idx = idx[(u[idx] - px) ** 2 + (v[idx] - py) ** 2 < r * r]
    return core.card_at_point((s * P[idx]) @ R.T + T, T, R, f_px, (W, H), (px, py), spin, r, upright)


_meas_cache = {}


def update_measure(g):
    """Cuánto mide A-B sobre los splats, en el mundo de la escena. Los extremos se ajustan una vez en el espacio
    de SHARP (card_at_point sin enderezar no depende de la pose ni de la escala): mover o escalar la escena
    solo multiplica por la escala. Devuelve la distancia o None."""
    import numpy as np
    if "sharp_meas_a" not in g.knobs():
        return None  # nodo anterior a las medidas
    job = _job(g)
    with g:
        cam, ax = nuke.toNode(job.get("cam", "")), nuke.toNode("SHARP_mundo")
    info = g["sharp_meas_info"]
    if cam is None or ax is None or g.input(0) is None:
        info.setValue("sin generar")
        return None
    W = g.input(0).width()
    a, b = g["sharp_meas_a"].value(), g["sharp_meas_b"].value()
    key = (_ply(g, job), tuple(a), tuple(b), W, cam["focal"].value(), cam["haperture"].value())
    if key not in _meas_cache:
        r = W / 100.0  # shortcut: radio fijo (~38 px en UHD), chico para no mezclar el fondo en el borde de un objeto; si falla en planos reales, hacerlo knob
        ends = []
        for name, p in (("A", a), ("B", b)):
            try:
                ends.append(np.array(_fit_at(g, job, cam, p, r, np.eye(3), 1.0, np.zeros(3), upright=False)["translate"]))
            except RuntimeError as exc:
                info.setValue("sin medir: %s, %s" % (name, str(exc).split(":")[0].rstrip(".").lower()))
                return None
        _meas_cache.clear()
        _meas_cache[key] = float(np.linalg.norm(ends[0] - ends[1]))
    d = _meas_cache[key] * ax["uniform_scale"].value()
    real = g["sharp_meas_len"].value()
    text = "A-B mide %.3f %s" % (d, "en el mundo del track" if _matchmove(g) else "m")
    if real > 0 and d > 0:
        text += " | medida real / escena = %.3f" % (real / d)
    info.setValue(text)
    return d


def fix_scale(g):
    """Botón fijar escala: lleva la altura de la cámara a la que hace que A-B mida la medida real."""
    d, real = update_measure(g), g["sharp_meas_len"].value()
    h = (_job(g).get("floor") or (0.0, 0.0, 0.0))[2]
    if _matchmove(g):
        nuke.message("Con mundo matchmove la escala la pone el track. Para fijarla con la medida, marca\n"
                     "'llevar el track al splat'.")
    elif h <= 0:
        nuke.message("La escala se fija con la altura de la cámara y no hay piso nivelado: marca 'nivelar piso'.")
    elif not d or real <= 0:
        nuke.message("Escribe la medida real y pon A y B sobre el plate (%s)." % g["sharp_meas_info"].value())
    else:
        # en el mundo del splat la escala es altura / h (0 = la de SHARP, cámara a h): escala nueva = actual · real / d
        g["sharp_cam_height"].setValue((g["sharp_cam_height"].value() or h) * real / d)
        apply_orient(g)  # en la GUI el knobChanged ya lo hizo; sin GUI hace falta


def update_card(g, quiet=True):
    """Pega la card viva (y la grilla) a la superficie bajo el punto. Toma los splats que la cámara de SHARP
    ve dentro del radio (el pase P de SplatRender 17.1v2 sale corrido (W-H)/2 en vertical: no se usa),
    los lleva al mundo y ajusta un plano. quiet = el error va al label de la card. Devuelve el ajuste o None."""
    import numpy as np
    job = _job(g)
    with g:
        cam, ax, grid = nuke.toNode(job.get("cam", "")), nuke.toNode("SHARP_mundo"), nuke.toNode("SHARP_card_grilla")
        mrg = nuke.toNode("SHARP_grilla_over")
    if mrg is not None and job.get("frame") is not None:
        # en matchmove la cámara del track es la de SHARP solo en el cuadro generado: ahí, y solo ahí, se ve la grilla
        mrg["disable"].setExpression("!parent.sharp_card_grid || SHARP_card_grilla.disable"
                                     + (" || frame != %d" % job["frame"] if _uses_track(g) and _render_with_cam(g) else ""))
    if grid is not None and grid.Class() != "CornerPin2D":
        grid = None  # nodo de la 0.7 (Card2 + ScanlineRender, no dibujaba): la grilla nueva llega con Generar
    card = nuke.toNode(job.get("card", "")) if job.get("card") else None
    if card is None or cam is None or ax is None or g.input(0) is None:
        return None
    W, H = g.input(0).width(), g.input(0).height()
    f_px = cam["focal"].value() / cam["haperture"].value() * W
    R, s, T = core.rot_zxy(*ax["rotate"].value()), ax["uniform_scale"].value(), np.array(ax["translate"].value())
    try:
        upright = g["sharp_card_upright"].value() if "sharp_card_upright" in g.knobs() else True
        fit = _fit_at(g, job, cam, g["sharp_pick"].value(), g["sharp_card_radius"].value(), R, s, T,
                      g["sharp_card_spin"].value(), upright)
    except RuntimeError as exc:
        if not quiet:
            nuke.message(str(exc))
        card["label"].setValue("sin ajustar: %s" % exc)
        return None
    w, h = g["sharp_card_size"].value()
    card["translate"].setValue(fit["translate"])
    card["rotate"].setValue(list(fit["rotate"]))
    card["scaling"].setValue([w, h, 1])
    if grid is not None:
        # esquinas de la card (local ±w/2, ±h/2) proyectadas por la cámara de SHARP, en el orden de from1..4
        Rc, c = core.rot_zxy(*fit["rotate"]), np.array(fit["translate"])
        corners = [R.T @ (c + Rc @ np.array([sx * w / 2, sy * h / 2, 0]) - T) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        visible = (not _render_with_cam(g) or _uses_track(g)) and all(d[2] < 0 for d in corners)
        if visible:
            for i, d in enumerate(corners, 1):
                grid["to%d" % i].setValue([W / 2.0 + f_px * d[0] / -d[2], H / 2.0 + f_px * d[1] / -d[2]])
        grid["disable"].setValue(not visible)
    card["label"].setValue("%.2f x %.2f m, a %.1f m" % (w, h, fit["distance"]))
    return dict(fit, f_px=f_px)


def _wire_cam(g):
    """Con algo en la entrada 'cam' el SplatRender usa esa cámara; si no, la de SHARP. Con el track llevado al
    splat renderiza como en matchmove (los splats con la pose del track, que ve lo mismo que la escena nivelada
    vista desde el track llevado a ella): la entrada 'cam' se usa tal cual y SHARP_mundo queda nivelado para Crear."""
    job = _job(g)
    use = _render_with_cam(g)  # antes del with: mira nodos de afuera y al volver deja el contexto en la raíz
    track = job.get("track") if use and _splat_track(g) else None
    mul = g["sharp_mm_scale"].value()
    with g:
        sr, own, gt = nuke.toNode("SplatRender"), nuke.toNode(job.get("cam", "")), nuke.toNode("SHARP_mundo_splats")
        if sr is not None and own is not None:
            sr.setInput(1, nuke.toNode("cam") if use else own)
            ts = nuke.toNode("SHARP_track_splats")
            if track and ts is None:
                ts = nuke.nodes.GeoTransform(name="SHARP_track_splats", rot_order="ZXY", xform_order="SRT")
                ts.setInput(0, gt.input(0))
                ts.setXYpos(gt.xpos() + 110, gt.ypos())
            if track:
                ts["rotate"].setValue(track["rotate"])
                ts["translate"].setValue(track["translate"])
                ts["uniform_scale"].setValue(track["scale"] * mul)
            sr.setInput(2, ts if track else gt)
            mx, mr = nuke.toNode("SHARP_matte_xf"), nuke.toNode("SHARP_matte_render")
            if mx is not None and mr is not None:  # el matte se ve igual que el render: misma cámara y mismo mundo
                _link(mx, ts if track else gt)
                mr.setInput(1, sr.input(1))
    if job.get("card"):
        update_card(g)  # la grilla solo calza desde la cámara de SHARP: se apaga con otra cámara


# --- escena -----------------------------------------------------------------------------------

def _track_points(src, frame):
    """Puntos en el mundo de cualquier nodo 3D, en ese cuadro: los del sistema nuevo (USD) desde su stage; los
    clásicos (PointCloudGenerator, ReadGeo, CameraTrackerPointCloud...) escritos con WriteGeo a un .abc temporal."""
    import numpy as np
    from pxr import Usd, UsdGeom

    def points(stage):
        t, out = Usd.TimeCode(frame), []
        for p in stage.Traverse():
            if p.IsA(UsdGeom.PointBased):
                attr = UsdGeom.PointBased(p).GetPointsAttr()
                pts = attr.Get(t) or attr.Get()
                if pts:
                    a = np.asarray(pts, float)
                    M = np.array(UsdGeom.Xformable(p).ComputeLocalToWorldTransform(t))
                    out.append((np.c_[a, np.ones(len(a))] @ M)[:, :3])
        return np.concatenate(out) if out else np.zeros((0, 3))

    stage = None
    for n in (src, _through(src, "file_path")):  # el stage de un Dot viene vacío: se pide al nodo de arriba
        stage = stage or (n.getStage() if n is not None and hasattr(n, "getStage") else None)  # en los nodos clásicos existe y da None
    P = points(stage) if stage else np.zeros((0, 3))
    if len(P):
        return P
    tmp = os.path.join(tempfile.gettempdir(), "sharp_splat_puntos_%d.abc" % os.getpid()).replace("\\", "/")
    with nuke.root():
        w = nuke.nodes.WriteGeo(file=tmp)
        w.setInput(0, src)
        try:
            nuke.execute(w, frame, frame)
        finally:
            nuke.delete(w)
    stage = Usd.Stage.Open(tmp)
    P = points(stage)
    del stage
    try:
        os.remove(tmp)
    except OSError:
        pass  # USD todavía lo tiene abierto: se pisa en la próxima lectura
    reader = _through(src, "file") or _through(src, "file_path")  # el lector puede estar detrás de un Dot
    path = next((reader[k].evaluate() for k in ("file", "file_path") if k in reader.knobs()), "") if reader else ""
    if not len(P) and path and os.path.isfile(path):
        # nubes exportadas de otros programas: Nuke descarta los vértices de un OBJ sin caras, y ReadGeo los de un PLY
        if path.lower().endswith(".obj"):
            with open(path) as f:
                P = np.array([l.split()[1:4] for l in f if l.startswith("v ")], float).reshape(-1, 3)
        else:
            try:
                P = points(Usd.Stage.Open(path))
            except Exception:
                pass  # formato que USD no abre: queda sin puntos y el estado lo dice
    return P


def _fit_track(g, job):
    """Pose y escala del mundo del matchmove: la cámara del track en el cuadro generado es la de SHARP."""
    cam, src, f = _through(g.input(1), "haperture"), g.input(2), job["frame"]
    if cam is None or "world_matrix" not in cam.knobs():
        raise RuntimeError("conecta la cámara del track en la entrada 'cam'")
    R, T = core.cam_pose(cam["world_matrix"].valueAt(f))
    if src is not None:
        P = _track_points(src, f)
        if not len(P):
            raise RuntimeError("%s no entregó puntos en el cuadro %d" % (src.name(), f))
        with g:
            scam = nuke.toNode(job["cam"])
        W, H = g.input(0).width(), g.input(0).height()
        f_px = scam["focal"].value() / scam["haperture"].value() * W
        u, v, Q = _projected(job["ply"], f_px, W, H)
        s, mad, n = core.scale_from_points(u, v, -Q[:, 2], P, R, T, f_px, (W, H))
        note = "escala %.3f con %d puntos de %s (dispersión %.1f %%)" % (s, n, src.name(), 100 * mad)
        if "sharp_depth_fix" in g.knobs() and g["sharp_depth_fix"].value():
            import numpy as np
            pu, pv, lr = core.track_ratios(u, v, -Q[:, 2], P, R, T, f_px, (W, H))
            field = core.depth_field(pu, pv, lr, (W, H), DEPTH_SIGMA)
            res = np.median(np.abs(lr - np.median(lr) - field(pu, pv)))
            if res > 0.8 * mad:  # ya calza: corregir solo movería splats con el ruido
                note += ", ya calza: profundidad sin ajustar"
            else:
                fix = "%s_prof_%08x.ply" % (job["ply"][:-4], zlib.crc32(np.round(np.c_[pu, pv, lr], 4).tobytes()
                                                                          + repr((W, H, f_px, DEPTH_SIGMA)).encode()))
                if not os.path.isfile(fix):  # los mismos puntos y la misma pose dan la misma copia: se reusa
                    core.correct_ply(job["ply"], fix, field, f_px, (W, H))
                note += ", ajustada a %.1f %%" % (100 * res)
                return dict(rotate=list(core.euler_zxy(R)), translate=[float(x) for x in T], scale=s, note=note, ply_fix=fix)
    else:
        s, tilt = core.floor_scale(R, T, core.floor_orient(*core.read_ply(job["ply"])))
        note = "escala %.3f por el piso (cámara a %.2f de Y=0; el piso de SHARP queda a %.1f° del track)" % (s, T[1], tilt)
    return dict(rotate=list(core.euler_zxy(R)), translate=[float(x) for x in T], scale=s, note=note)


def orient(g):
    """Hilo principal. Mundo nivelado: busca el piso (si 'nivelar piso' está marcado). Mundo matchmove: pose de
    la cámara del track y escala. Lo guarda y aplica."""
    job = _job(g)
    pose = lambda j: (j.get("world", WORLDS[0]), (j.get("track") or {}).get("rotate"), (j.get("track") or {}).get("translate"))  # noqa: E731
    before = pose(job)
    job["world"] = WORLDS[1] if _matchmove(g) else WORLDS[0]  # el mundo de SHARP_mundo
    job["floor"], job["floor_note"] = None, "sin nivelar"
    job.pop("track", None)
    job.pop("track_err", None)
    if _uses_track(g):
        try:
            job["track"] = _fit_track(g, job)
        except RuntimeError as exc:
            job["track_err"] = job["floor_note"] = "matchmove: %s" % exc
    if not _matchmove(g) and g["sharp_orient_on"].value():
        try:
            job["floor"] = core.floor_orient(*core.read_ply(job["ply"]))
        except RuntimeError as exc:
            job["floor_note"] = str(exc)
    _save_job(g, job)
    if pose(job) != before and "sharp_crop_on" in g.knobs() and g["sharp_crop_on"].value():
        apply_orient(g, crop=False)
        fit_crop(g)  # la caja está en metros del mundo anterior: en el nuevo dejaría fuera casi todo
    else:
        apply_orient(g)
    _wire_cam(g)  # el mundo decide con qué cámara renderiza el nodo


def apply_orient(g, crop=True):
    """Hilo principal, sin leer el PLY. Axis = piso guardado + escala de la altura + ajuste manual.
    El ajuste se suma a los ángulos: Y gira la escena en el mundo; X y Z corrigen tilt y roll."""
    job = _job(g)
    with g:
        ax = nuke.toNode("SHARP_mundo")
    if ax is None:
        return
    track = job.get("track") if _matchmove(g) else None
    if track:  # la cámara de SHARP queda donde está la del track en el cuadro generado; escala desde la cámara
        mul = g["sharp_mm_scale"].value()
        ax["rotate"].setValue(track["rotate"])
        ax["translate"].setValue(track["translate"])
        ax["uniform_scale"].setValue(track["scale"] * mul)
        _follow(g, ax)
        _status(g, "%s | %s%s" % (job.get("status", ""), track["note"], " × %.3f" % mul if mul != 1 else ""))
        if job.get("card"):
            update_card(g)
        update_measure(g)
        if crop:
            apply_crop(g)
        return
    rx, rz, h = job.get("floor") or (0.0, 0.0, 0.0)
    height = g["sharp_cam_height"].value()
    s = height / h if height > 0 and h > 0 else 1.0  # escala uniforme desde la cámara: el render no cambia
    adj = lambda k: g[k].value() if k in g.knobs() else [0.0, 0.0, 0.0]  # nodos de la 0.2 no lo tienen
    ar, ap = adj("sharp_adj_rot"), adj("sharp_adj_pos")
    ax["rotate"].setValue([rx + ar[0], ar[1], rz + ar[2]])
    ax["uniform_scale"].setValue(s)
    ax["translate"].setValue([ap[0], h * s + ap[1], ap[2]])
    _follow(g, ax)
    note = job.get("floor_note", "")
    if job.get("floor"):
        note = "cámara a %.2f m del piso, tilt %.1f, roll %.1f" % (h * s, rx, rz)
    if _splat_track(g):
        x = _track_to_splat(g, job, ax)
        axn = _track_axis(g)
        if x and axn is not None:
            _set_xform(axn, *x)  # el Axis que sacó Crear sigue a la escena
        note += " | " + ("track × %.3f" % x[1] if x else job.get("track_err", "sin track"))
        _wire_cam(g)  # escala ×: la pose del track en el render
    _status(g, "%s | %s" % (job.get("status", ""), note))
    if job.get("card"):
        update_card(g)  # la card viva sigue al mundo
    update_measure(g)
    if crop:
        apply_crop(g)  # la caja está en el mundo: si el mundo se mueve, cambia qué queda dentro


FOLLOW = ("Camera3", "Card2", "GeoCard", "GeoTransform", "TransformGeo", "GeoDistantLight")  # lo sacado que sigue al mundo del nodo


def _world_xf(ax):
    return [list(ax["rotate"].value()), list(ax["translate"].value()), ax["uniform_scale"].value()]


def _follow_add(g, nodes):
    """Registra lo que sacó Crear (con valores en el mundo de ahora) para que siga a los controles de la escena."""
    with g:
        ax = nuke.toNode("SHARP_mundo")
    job = _job(g)
    job["world_xf"] = _world_xf(ax)
    job["follow"] = job.get("follow", []) + [n.fullName() for n in nodes if n.Class() in FOLLOW]
    _save_job(g, job)


def _follow(g, ax):
    """Lo sacado con Crear sigue al mundo del nodo: le aplica el cambio de SHARP_mundo desde la última vez (giro,
    escala y traslado; SRT y ZXY, como lo deja Crear). Las cámaras no se escalan: su imagen no cambiaría."""
    import numpy as np
    job = _job(g)
    now, before = _world_xf(ax), job.get("world_xf")
    job["world_xf"] = now
    if before and before != now and job.get("follow"):
        k = now[2] / before[2]
        Rd = core.rot_zxy(*now[0]) @ core.rot_zxy(*before[0]).T
        td = np.array(now[1]) - k * Rd @ np.array(before[1])
        alive = []
        with nuke.root():
            for name in job["follow"]:
                n = nuke.toNode(name)
                if n is None:
                    continue  # lo borraste: sale de la lista
                alive.append(name)
                knobs = [n[x] for x in ("translate", "rotate", "uniform_scale")]
                if (n["rot_order"].value(), n["xform_order"].value()) != ("ZXY", "SRT") or                         any(x.isAnimated() or x.hasExpression() for x in knobs):
                    continue  # shortcut: animado, enlazado o con otro orden de giro queda quieto; hornear la delta si hace falta
                n["rotate"].setValue(list(core.euler_zxy(Rd @ core.rot_zxy(*n["rotate"].value()))))
                n["translate"].setValue([float(v) for v in k * Rd @ np.array(n["translate"].value()) + td])
                if "haperture" not in n.knobs():
                    n["uniform_scale"].setValue(n["uniform_scale"].value() * k)
        job["follow"] = alive
    _save_job(g, job)


def _track_to_splat(g, job, ax):
    """(rotate ZXY, escala, translate) que lleva el mundo del track al del splat: en el cuadro generado deja la
    cámara del track donde está la de SHARP. Sigue a nivelar, altura, girar, mover y escala ×. None sin track."""
    import numpy as np
    track = job.get("track")
    if not track or ax is None:
        return None
    k = ax["uniform_scale"].value() / (track["scale"] * g["sharp_mm_scale"].value())
    Ra = core.rot_zxy(*ax["rotate"].value()) @ core.rot_zxy(*track["rotate"]).T
    t = np.array(ax["translate"].value()) - k * Ra @ np.array(track["translate"])
    return list(core.euler_zxy(Ra)), k, [float(v) for v in t]


def _set_xform(n, rotate, scale, translate):
    n["rot_order"].setValue("ZXY")
    n["xform_order"].setValue("SRT")
    n["rotate"].setValue(rotate)
    n["uniform_scale"].setValue(scale)
    n["translate"].setValue(translate)


def export_track(g, bake=False):
    """Crear > Track en el mundo del splat: una copia de la cámara del track y la geometría de 'puntos' con un
    transform, ya en el mundo nivelado. Enlazado: cuelgan de un Axis que el nodo mantiene al día. Horneado: la
    cámara con una llave por cuadro y el transform con valores fijos, sin nada enlazado."""
    import numpy as np
    job = _job(g)
    with g:
        ax = nuke.toNode("SHARP_mundo")
    cam, src, x = _through(g.input(1), "haperture"), g.input(2), _track_to_splat(g, job, ax)
    if not _splat_track(g) or cam is None or x is None:
        nuke.message("Para sacar el track: mundo matchmove con 'llevar el track al splat' marcado, "
                     "la cámara del track en 'cam' y Generar.")
        return []
    axn = None if bake else _track_axis(g)
    root, made = nuke.root(), []
    with root:
        if not bake and axn is None:
            axn = nuke.nodes.Axis3()
            axn.setName(g.name() + "_track1", uncollide=True)
            axn["label"].setValue("track → splat")
            job["track_axis"] = axn.name()
            _save_job(g, job)
            made.append(axn)
        if axn is not None:
            _set_xform(axn, *x)
        c = _clone(cam, g.name() + "_track_cam1")
        c["label"].setValue("horneada" if bake else "")
        made.append(c)
        if bake:
            A = np.eye(4)
            A[:3, :3], A[:3, 3] = x[1] * core.rot_zxy(*x[0]), x[2]
            for k, v in (("rot_order", "ZXY"), ("xform_order", "SRT"), ("uniform_scale", 1), ("scaling", [1, 1, 1]),
                         ("skew", [0, 0, 0]), ("pivot", [0, 0, 0]), ("pivot_translate", [0, 0, 0]),
                         ("pivot_rotate", [0, 0, 0]), ("useMatrix", False)):
                if k in c.knobs():
                    c[k].clearAnimated()
                    c[k].setValue(v)
            for k in ("translate", "rotate"):
                c[k].clearAnimated()
                c[k].setAnimated()
            prev = None
            for f in range(int(root["first_frame"].value()), int(root["last_frame"].value()) + 1):
                Rf, Tf = core.cam_pose((A @ np.array(cam["world_matrix"].valueAt(f), float).reshape(4, 4)).ravel())
                e = np.array(core.euler_zxy(Rf))
                if prev is not None:
                    e -= 360 * np.round((e - prev) / 360)  # sin saltos de vuelta completa entre cuadros
                prev = e
                for i in range(3):
                    c["rotate"].setValueAt(float(e[i]), f, i)
                    c["translate"].setValueAt(float(Tf[i]), f, i)
        else:
            # shortcut: la copia toma los knobs, no el padre de la cámara del track; si el track cuelga de algo, usar el horneado
            c.setInput(0, axn)
        if src is not None:
            new3d = hasattr(src, "getStage") and src.getStage() is not None
            tg = nuke.nodes.GeoTransform() if new3d else nuke.nodes.TransformGeo()
            tg.setName(g.name() + "_track_geo1", uncollide=True)
            tg.setInput(0, src)
            _set_xform(tg, *x)
            if not bake:
                _link(tg, axn)
            made.append(tg)
        for i, n in enumerate(made):
            n.setXYpos(g.xpos() + 200 + 120 * i, g.ypos() - 150)
        for n in nuke.selectedNodes():
            n.setSelected(False)
        for n in made:
            n.setSelected(True)
    return made


def _geo():
    """Dentro del grupo: el GeoReference de la escena (el del matte es otro)."""
    gt = nuke.toNode("SHARP_mundo_splats")
    return gt.input(0) if gt is not None else None


def _world(g):
    """(GeoReference, R, escala, T) del mundo nivelado, o None si no hay escena generada."""
    with g:
        ax, geo = nuke.toNode("SHARP_mundo"), _geo()
    if ax is None or geo is None:
        return None
    return geo, core.rot_zxy(*ax["rotate"].value()), ax["uniform_scale"].value(), ax["translate"].value()


def fit_crop(g):
    """Botón ajustar a la escena. La cámara de SHARP está en el origen de su espacio: en el mundo, en T."""
    job, w = _job(g), _world(g)
    if not job.get("ply") or w is None:
        nuke.message("Primero aprieta Generar.")
        return
    _, R, s, T = w
    g["sharp_crop_box"].setValue(core.fit_box(core.to_world(core.read_ply(_ply(g, job))[0], R, s, T), T))
    apply_crop(g)


_timers = {}  # (Group, función) -> Timer pendiente


def _later(g, fn, delay=0.4):
    """Desde knobChanged: corre fn(g) una vez, fuera del callback y después del último cambio (arrastrar la caja
    manda un cambio por paso). Cambiar la geometría o ejecutar un WriteGeo dentro del callback da "I'm already
    executing something else" o cierra Nuke."""
    if not nuke.GUI:  # sin ventana no hay bucle de eventos que corra el diferido
        return fn(g)
    key = (g.fullName(), fn.__name__)
    if key in _timers:
        _timers[key].cancel()

    def run():
        _timers.pop(key, None)
        node = nuke.toNode(key[0])
        if node is not None:
            try:
                fn(node)
            except Exception as exc:
                _status(node, "error: %s" % exc)

    t = threading.Timer(delay, lambda: nuke.executeInMainThread(run))
    _timers[key] = t
    t.start()


def _crop_later(g, delay=0.4):
    _later(g, apply_crop, delay)


def _drop_unused(path):
    """Borra una copia vieja (recortada o juntada) si ningún GeoReference la usa (las sacadas con Crear la conservan).
    Nunca un PLY de SHARP: solo nombres de copia, y las rutas se comparan normalizadas (con \\ y / el original
    parecía otro archivo y se borraba)."""
    same = lambda a, b: os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))  # noqa: E731
    if path and re.search(r"_(crop|juntos|prof|matte|proxy)_[0-9a-f]{8}\.ply$", path) and os.path.isfile(path) and not any(
            # sin filtro de clase: con allNodes("GeoReference", recurseGroups=True) Nuke 17.1 no entra en los grupos
            # y daba por libre (y borraba) el PLY que usa el nodo por dentro (medido 2026-12-01)
            same(n["file_path"].value(), path) for n in nuke.allNodes(recurseGroups=True) if n.Class() == "GeoReference"):
        try:
            os.remove(path)
        except OSError:
            pass  # abierta por Nuke: queda en output de ComfyUI con el resto de la corrida


def apply_crop(g):
    """Apunta el GeoReference a una copia del PLY con solo lo que está dentro de la caja, o al original.
    Una copia por caja y mundo: con la ruta nueva Nuke la carga sin reload, y lo sacado con Crear no cambia."""
    job, w = _job(g), _world(g)
    if "sharp_crop_on" not in g.knobs() or not job.get("ply") or w is None:
        return
    geo, R, s, T = w
    path = base = _ply(g, job)
    if g["sharp_crop_on"].value():
        shaped = _crop_shape(g)
        if shaped:
            try:
                box = _shape(g)
            except (RuntimeError, ValueError) as exc:
                g["sharp_crop_info"].setValue(str(exc))
                return
            key = repr([box] + [round(v, 4) for v in list(R.ravel()) + [s] + list(T)])
        else:
            box = g["sharp_crop_box"].value()
            if not all(box[i + 3] > box[i] for i in range(3)):  # caja sin volumen = sin ajustar todavía
                return fit_crop(g)
            key = repr([round(v, 4) for v in list(box) + list(R.ravel()) + [s] + list(T)])
        path = "%s_crop_%08x.ply" % (base[:-4], zlib.crc32(key.encode()))
        if os.path.isfile(path):  # esta misma caja ya se recortó: se reusa
            with open(path, "rb") as f:
                kept = int(re.search(rb"element vertex (\d+)", f.read(1024)).group(1))
            g["sharp_crop_info"].setValue("quedan %d splats" % kept)
        else:
            try:
                kept, total = core.crop_ply(base, path, box, R, s, T)
                g["sharp_crop_info"].setValue("quedan %d de %d splats" % (kept, total) + (
                    ": la caja quedó fuera, aprieta ajustar" if kept < 0.01 * total and not shaped else ""))
            except (RuntimeError, ValueError) as exc:  # vacía o forma rota: queda sin recortar y lo dice
                g["sharp_crop_info"].setValue(str(exc))
                path = base
    else:
        g["sharp_crop_info"].setValue("sin recortar")
    old = geo["file_path"].value()
    if old != path:
        geo["file_path"].setValue(path)
        if old not in (job["ply"], base):
            _drop_unused(old)
    apply_matte(g)  # el matte sale de lo que quedó después del recorte


# --- forma (FieldShape) -----------------------------------------------------------------------------

def _crop_shape(g):
    return "sharp_crop_with" in g.knobs() and g["sharp_crop_with"].value() == "forma"


def _uses_shape(g):
    k = g.knobs()
    return ("sharp_crop_on" in k and k["sharp_crop_on"].value() and _crop_shape(g)) or (
        "sharp_matte_on" in k and k["sharp_matte_on"].value())


def _shape_node(g):
    with g:
        inp = nuke.toNode("forma")
    return _through(g.input(int(inp["number"].value())), "shape") if inp is not None else None


def _shape(g):
    """La FieldShape de la entrada 'forma' en el cuadro actual, como la quiere core.inside_shape. Por Tcl, como en
    DBS: 'value X.knob.matrix' es su transformación completa (con skew y pivotes)."""
    fs = _shape_node(g)
    if fs is None or fs.Class() != "FieldShape":
        with g:
            old = nuke.toNode("forma") is None
        raise RuntimeError("conecta una FieldShape a la entrada 'forma'" + (" (este nodo es anterior a la 0.12: crea uno"
                                                                             " nuevo)" if old else ""))
    tcl = lambda k: nuke.tcl("value %s.knob.%s" % (fs.fullName(), k))  # noqa: E731
    s = {"shape": tcl("shape"), "matrix": core.shape_matrix(tcl("matrix"))}
    for k in ("radius", "height", "top_radius", "minor_radius"):
        s[k] = float(tcl(k))
    for k in ("bounds", "point_a", "point_b"):
        s[k] = [float(v) for v in tcl(k).split()]
    return s


def shape_changed():
    """knobChanged de todas las FieldShape (lo registra register()): los nodos SHARP que la usan rehacen recorte y matte.
    shortcut: una forma animada se lee en el cuadro actual y no se rehace al cambiar de cuadro."""
    fs, k = nuke.thisNode(), nuke.thisKnob()
    if k.name() in ("xpos", "ypos", "selected", "name", "label", "showPanel", "hidePanel", "inputChange"):
        return
    for g in nuke.allNodes("Group"):
        if "sharp_job" in g.knobs() and _uses_shape(g) and _shape_node(g) is fs:
            _crop_later(g)


def apply_matte(g):
    """Matte de la forma en el alpha de la salida: una copia de los splats del render, blancos dentro de la forma y
    negros fuera, renderizada por la misma cámara y en el mismo mundo, y su rojo copiado al alpha."""
    w = _world(g)
    if "sharp_matte_on" not in g.knobs() or w is None:
        return
    with g:
        cp = nuke.toNode("SHARP_matte_alpha")
    if not g["sharp_matte_on"].value():
        if cp is not None:
            cp["disable"].setValue(True)
        g["sharp_matte_info"].setValue("")
        return
    geo, R, s, T = w
    src = geo["file_path"].value()
    try:
        shape = _shape(g)
        key = repr([src, os.path.getmtime(src), shape] + [round(v, 4) for v in list(R.ravel()) + [s] + list(T)])
        path = "%s_matte_%08x.ply" % (src[:-4], zlib.crc32(key.encode()))
        if not os.path.isfile(path):
            inside, total = core.matte_ply(src, path, shape, R, s, T)
            g["sharp_matte_info"].setValue("%d de %d splats dentro" % (inside, total))
        elif "dentro" not in g["sharp_matte_info"].value():
            g["sharp_matte_info"].setValue("listo")
    except (RuntimeError, ValueError) as exc:
        g["sharp_matte_info"].setValue(str(exc))
        return
    with g:
        mg = nuke.toNode("SHARP_matte_geo")
        made = mg is None
        if made:  # se arma la primera vez: Generar rearma el interior sin él
            sr, out = nuke.toNode("SplatRender"), nuke.toNode("Output1")
            mg = _clone(geo, "SHARP_matte_geo")
            mx = nuke.nodes.GeoTransform(name="SHARP_matte_xf")
            mx.setInput(0, mg)
            mr = nuke.nodes.SplatRender(name="SHARP_matte_render")
            mr.setInput(0, sr.input(0))
            mr.setInput(2, mx)
            cp = nuke.nodes.Copy(name="SHARP_matte_alpha")
            cp["from0"].setValue("rgba.red")
            cp["to0"].setValue("rgba.alpha")
            cp.setInput(0, out.input(0))
            cp.setInput(1, mr)
            out.setInput(0, cp)
            for i, n in enumerate((mg, mx, mr)):
                n.setXYpos(sr.xpos() + 250, sr.ypos() - 140 + 70 * i)
            cp.setXYpos(out.xpos(), out.ypos() - 50)
        old = mg["file_path"].value()
        mg["file_path"].setValue(path)
        cp["disable"].setValue(False)
    if old != path:
        _drop_unused(old)
    if made:
        _wire_cam(g)  # cámara y mundo del render


MERGE_TOL = 10.0  # %: diferencia de profundidad hasta la que dos splats se toman como la misma superficie


def merge(groups=None, gr=None):
    """Menú 'SHARP Splat: juntar seleccionados'. Escribe un solo PLY con los splats de los nodos elegidos, cada uno
    en su mundo y con su recorte, y crea un GeoReference con él (sin transform: ya está en el mundo). Cada splat
    completa lo que los otros no ven: donde dos ven la misma superficie queda la mejor vista (core.overlap_keep).
    gr = el GeoReference de un juntar anterior (botón 'volver a juntar'): rehace su PLY con su tolerancia."""
    if gr is not None:
        with nuke.root():
            groups = [nuke.toNode(n) for n in gr["sharp_merge_from"].value().split(",")]
        groups = [g for g in groups if g is not None]
    groups = groups or [n for n in nuke.selectedNodes("Group") if "sharp_job" in n.knobs()]
    used, items, cams = [], [], []
    for g in groups:
        w = _world(g)
        with g:
            cam = nuke.toNode(_job(g).get("cam", ""))
        if w is not None and cam is not None and g.input(0) is not None:
            geo, R, s, T = w
            W, H = g.input(0).width(), g.input(0).height()
            used.append(g)
            items.append((geo["file_path"].value(), R, s, T))
            cams.append((cam["focal"].value() / cam["haperture"].value() * W, (W, H)))
    if len(items) < 2:
        nuke.message("Selecciona dos o más nodos SHARP Splat ya generados y con el plate conectado.")
        return None
    tol = gr["sharp_merge_tol"].value() if gr is not None else MERGE_TOL
    key = repr([(p, [round(float(v), 5) for v in list(np_ravel(R)) + [s] + list(T)]) for p, R, s, T in items] + [cams, tol])
    dst = "%s_juntos_%08x.ply" % (_job(used[0])["ply"][:-4], zlib.crc32(key.encode()))
    n, gone = core.merge_plys(items, dst, cams, tol / 100.0)
    with nuke.root():
        if gr is None:
            gr = nuke.nodes.GeoReference()
            gr.setName("SHARP_juntos1", uncollide=True)
            gr.setXYpos(used[0].xpos() + 200, used[0].ypos() + 120)
            gr.addKnob(nuke.Tab_Knob("sharp_merge_tab", "juntar"))
            k = nuke.Double_Knob("sharp_merge_tol", "tolerancia (%)")
            k.setTooltip("Diferencia de profundidad hasta la que dos splats se toman como la misma superficie:\n"
                         "ahí queda solo el de la cámara que la ve más cerca. Súbela si quedan superficies dobles;\n"
                         "bájala si se pierden objetos cerca de una pared. 0 = quedan todos.")
            k.setRange(0, 30)
            k.setValue(MERGE_TOL)
            gr.addKnob(k)
            b = nuke.PyScript_Knob("sharp_merge_again", "volver a juntar",
                                   "import sharp_splat.node as n; n.merge(gr=nuke.thisNode())")
            b.setTooltip("Rehace el PLY con los mismos nodos (en su estado actual) y esta tolerancia.")
            gr.addKnob(b)
            src = nuke.String_Knob("sharp_merge_from", "")
            src.setFlag(nuke.INVISIBLE)
            gr.addKnob(src)
            _proxy_tab(gr)
        old = [gr["file_path"].value()] + ([gr["sharp_proxy_src"].value()] if "sharp_proxy_src" in gr.knobs() else [])
        gr["sharp_merge_from"].setValue(",".join(g.name() for g in used))
        gr["file_path"].setValue(dst)
        gr["label"].setValue("%d splats de %s\n%d repetidos fuera" % (n, " + ".join(g.name() for g in used), gone))
        if "sharp_proxy_on" in gr.knobs() and gr["sharp_proxy_on"].value():
            gr["sharp_proxy_src"].setValue(dst)
            apply_proxy(gr)  # el proxy del PLY nuevo
    for o in old:
        if o and o not in (dst, gr["file_path"].value()):
            _drop_unused(o)  # el PLY del juntar anterior y su proxy, si nadie más los usa
    return gr


PROXY_SPLATS = 300000  # desde unos 300 mil splats el viewer 3D se pone lento (DBS); SHARP saca ~1,2 M por cuadro


def _proxy_tab(gr):
    """Pestaña 'proxy' en un GeoReference de splats sacado con Crear o juntado: una copia liviana para el viewer 3D."""
    gr.addKnob(nuke.Tab_Knob("sharp_proxy_tab", "proxy"))
    k = nuke.Boolean_Knob("sharp_proxy_on", "usar proxy")
    k.setTooltip("Cambia los splats por una copia con solo los más visibles (opacidad × área), para que el viewer 3D\n"
                 "ande fluido. El render también la usa: desmárcalo para el render final.")
    gr.addKnob(k)
    k = nuke.Int_Knob("sharp_proxy_n", "splats")
    k.setTooltip("Cuántos splats deja el proxy. SHARP saca unos 1,2 millones por cuadro; 100 mil se ve bien\n"
                 "pero pierde el detalle más fino.")
    k.setValue(PROXY_SPLATS)
    gr.addKnob(k)
    gr.addKnob(nuke.Text_Knob("sharp_proxy_info", "", ""))
    k = nuke.String_Knob("sharp_proxy_src", "")  # el PLY completo mientras se usa el proxy
    k.setFlag(nuke.INVISIBLE)
    gr.addKnob(k)
    gr["knobChanged"].setValue("import sharp_splat.node as n; n.proxy_changed()")


def proxy_changed():
    if nuke.thisKnob().name() in ("sharp_proxy_on", "sharp_proxy_n"):
        _later(nuke.thisNode(), apply_proxy, 0.2)  # cambiar file_path dentro del callback puede trabar Nuke


def apply_proxy(gr):
    """Apunta el GeoReference al proxy (lo escribe la primera vez) o de vuelta al PLY completo."""
    full = gr["sharp_proxy_src"].value() or gr["file_path"].value()
    path, info = full, ""
    if gr["sharp_proxy_on"].value():
        n = int(gr["sharp_proxy_n"].value())
        path = "%s_proxy_%08x.ply" % (full[:-4], zlib.crc32(repr((full, os.path.getmtime(full), n)).encode()))
        if not os.path.isfile(path):
            try:
                kept, total = core.decimate_ply(full, path, n)
            except RuntimeError as exc:
                gr["sharp_proxy_info"].setValue(str(exc))
                return
            info = "%d de %d splats" % (kept, total)
        else:
            info = "%d splats" % n
    old = gr["file_path"].value()
    gr["sharp_proxy_src"].setValue(full if path != full else "")
    gr["file_path"].setValue(path)
    gr["sharp_proxy_info"].setValue(info)
    if old not in (path, full):
        _drop_unused(old)  # el proxy anterior; nunca el PLY completo


def _upstream(n):
    """El primer nodo arriba de n que cambia la imagen (salta Dots y NoOps)."""
    while n is not None and n.Class() in ("Dot", "NoOp"):
        n = n.input(0)
    return n


def survey(nodes=None, ask=True):
    """Menú 'SHARP Splat: survey al CameraTracker'. Con un nodo SHARP Splat y un CameraTracker seleccionados, da a
    cada user track que se ve en el cuadro generado su posición 3D sobre el splat (survey, en el mundo del splat:
    nivelado y en metros; una medida del set entra por 'fijar escala'). Después hay que apretar Solve (desde Python
    no se puede). Devuelve un resumen."""
    import numpy as np
    nodes = nodes or nuke.selectedNodes()
    gs = [n for n in nodes if n.Class() == "Group" and "sharp_job" in n.knobs() and _job(n).get("cam")]
    cts = [n for n in nodes if n.Class() == "CameraTracker"]
    if len(gs) != 1 or len(cts) != 1 or gs[0].input(0) is None or cts[0].input(0) is None:
        nuke.message("Selecciona un nodo SHARP Splat ya generado y un CameraTracker, los dos con su plate conectado.")
        return None
    g, ct = gs[0], cts[0]
    if _matchmove(g):
        nuke.message("El survey sale del mundo del splat (nivelado y en metros): pon 'mundo' en splat o marca\n"
                     "'llevar el track al splat'.")
        return None
    a, b = g.input(0), ct.input(0)
    if (a.width(), a.height()) != (b.width(), b.height()):
        nuke.message("El CameraTracker trackea una imagen de %dx%d y el nodo usa una de %dx%d: tienen que ser la misma."
                     % (b.width(), b.height(), a.width(), a.height()))
        return None
    if _upstream(a) is not _upstream(b) and ask and not nuke.ask(
            "El CameraTracker trackea %s y el nodo SHARP usa %s. Tienen que ser la misma imagen, con la misma\n"
            "distorsión: si no, el survey queda corrido. ¿Sigo?" % (_upstream(b).name(), _upstream(a).name())):
        return None
    job = _job(g)
    f, W = job["frame"], a.width()
    with g:
        cam = nuke.toNode(job["cam"])
    _, R, s, T = _world(g)
    ct.showControlPanel()  # sin el panel, Nuke no arma las filas de la tabla y linkableKnobs sale vacío
    ut = ct["userTracks"]
    tracks = [k for k in ct.linkableKnobs(nuke.KnobType.eXYKnob) if len(k.indices()) == 2]
    done, skipped = [], []
    for i, k in enumerate(tracks):
        ix, iy = (int(v) for v in k.indices())
        name = "user track %d" % (i + 1)
        n = ut.getNumKeys(ix)
        if not ut.value(ix - 2) or not n or not ut.getKeyTime(0, ix) <= f <= ut.getKeyTime(n - 1, ix):
            skipped.append("%s (apagado o sin track en el %d)" % (name, f))
            continue
        x, y = ut.getValueAt(f, ix), ut.getValueAt(f, iy)
        try:
            P = _fit_at(g, job, cam, (x, y), W / 100.0, R, s, np.array(T), upright=False)["translate"]
        except RuntimeError as exc:
            skipped.append("%s (%s)" % (name, str(exc).split(":")[0].rstrip(".").lower()))
            continue
        ut.setValue(1, ix + 6)  # columnas de la fila: ... x y lx ly rx ry survey X Y Z error ...
        for c, v in zip((7, 8, 9), P):
            ut.setValue(float(v), ix + c)
        done.append(name)
    ct.hideControlPanel()  # con el panel abierto la tabla se redibuja en cada cambio
    # la transformación de Scene se suma encima del solve: con survey el mundo ya es el del splat
    reset = [k for k in ("translate", "rotate", "scaling", "uniform_scale", "skew") if k in ct.knobs() and ct[k].notDefault()]
    for k in reset:
        ct[k].resetToDefault()
    text = "Survey en %d user tracks (cuadro %d)." % (len(done), f)
    if len(done) < 3:
        text += "\nCon menos de 3 no alcanza para fijar posición, giro y escala."
    if reset:
        text += "\nLa transformación de la pestaña Scene volvió a cero (%s): el survey ya pone el mundo." % ", ".join(reset)
    if skipped:
        text += "\nSin survey: %s." % ", ".join(skipped)
    text += "\nAprieta Solve en %s." % ct.name()
    if nuke.GUI:
        nuke.message(text)
    return dict(done=done, skipped=skipped, reset=reset, text=text)


def np_ravel(R):
    import numpy as np
    return np.asarray(R).ravel()


def _clone(src, name):
    """Copia afuera (contexto actual) con los knobs no default de src, sin entradas."""
    n = getattr(nuke.nodes, src.Class())()
    script = src.writeKnobs(nuke.WRITE_NON_DEFAULT_ONLY | nuke.TO_SCRIPT)
    n.readKnobs("\n".join(l for l in script.split("\n") if not l.startswith(("name ", "xpos ", "ypos ", "selected "))))
    n.setName(name, uncollide=True)
    return n


def _bake(node, ax, scale=True):
    """Transform fijo igual al del Axis SHARP_mundo (rot_order ZXY, SRT)."""
    node["rot_order"].setValue("ZXY")
    node["xform_order"].setValue("SRT")
    node["rotate"].setValue(ax["rotate"].value())
    node["translate"].setValue(ax["translate"].value())
    if scale:
        node["uniform_scale"].setValue(ax["uniform_scale"].value())


def _projection(g, job, cam, ax, proj_cam, mesh):
    """Setup de proyección clásico (Project3D2 + ApplyMaterial + ScanlineRender; el ScanlineRender2 de 17.1 falla
    con cámaras rotadas): el plate congelado en el cuadro de SHARP, proyectado con la cámara de SHARP sobre la
    malla proxy, sobre las cards de Nueva card y sobre una card de fondo a la distancia mediana de los splats
    (respaldo para los hoyos). Renderiza con lo que esté en la
    entrada 'cam'; si no hay nada, con una copia de la cámara para animar. Ubica sus nodos bajo proj_cam."""
    import numpy as np
    base = g.name()
    W, H = g.input(0).width(), g.input(0).height()
    hap, focal = cam["haperture"].value(), cam["focal"].value()
    d = ax["uniform_scale"].value() * float(np.median(-_projected(job["ply"], focal / hap * W, W, H)[2][:, 2]))
    hold = nuke.nodes.FrameHold(first_frame=job["frame"])
    hold.setInput(0, g.input(0))
    proj = nuke.nodes.Project3D2()
    proj.setName(base + "_proy1", uncollide=True)
    proj.setInput(0, hold)
    proj.setInput(1, proj_cam)
    proj_cam["label"].setValue("proyector f%d" % job["frame"])
    card = nuke.nodes.Card2()
    card.setName(base + "_fondo1", uncollide=True)
    card["image_aspect"].setValue(False)
    card["rot_order"].setValue("ZXY")
    card["rotate"].setValue(ax["rotate"].value())  # mira a la cámara: mismo giro, corrida d hacia su -Z
    card["translate"].setValue(list(np.array(ax["translate"].value()) + core.rot_zxy(*ax["rotate"].value()) @ [0, 0, -d]))
    w = d * hap / focal
    card["scaling"].setValue([w, w * H / W, 1])
    card["label"].setValue("%.1f m" % d)
    cards = []  # las de Nueva card (la viva y las fijas), como Card2: el ScanlineRender clásico no ve los GeoCard
    for gc in nuke.allNodes("GeoCard"):
        if re.match(re.escape(base) + r"_card\d+$", gc.name()):
            c = nuke.nodes.Card2()
            c.setName(gc.name() + "_proy", uncollide=True)
            c["image_aspect"].setValue(False)  # 1 x 1 como el GeoCard: el tamaño va en scaling
            c["rot_order"].setValue("ZXY")
            for k in ("translate", "rotate", "scaling"):
                c[k].setValue(gc[k].value())
            cards.append(c)
    cards.append(card)
    scene = nuke.nodes.Scene()
    mats = []
    for i, geo in enumerate([mesh] + cards if mesh is not None else cards):
        am = nuke.nodes.ApplyMaterial()
        am.setInput(0, geo)
        am.setInput(1, proj)
        scene.setInput(i, am)
        mats.append(am)
    track = export_track(g) if _splat_track(g) else []  # la cámara del track llevada al splat, colgada del Axis
    rcam = next((n for n in track if "haperture" in n.knobs()), None) or g.input(1)
    own = rcam is None
    if own:
        rcam = _clone(proj_cam, base + "_rendercam1")
        rcam["label"].setValue("")
    bg = nuke.nodes.Multiply(channels="rgba", value=0, label="bg")
    bg.setInput(0, hold)
    sr = nuke.nodes.ScanlineRender()
    sr.setName(base + "_proy_render1", uncollide=True)
    sr.setInput(0, bg)
    sr.setInput(1, scene)
    sr.setInput(2, rcam)
    x, y = proj_cam.xpos(), proj_cam.ypos()
    pos = [(hold, 240, 0), (proj, 240, 80), (scene, 240, 230), (bg, 360, 230), (sr, 240, 310)]
    pos += [(c, 360 + 120 * i, 80) for i, c in enumerate(cards)]
    pos += [(am, 360 + 120 * cards.index(am.input(0)) if am.input(0) in cards else 120, 160) for am in mats]
    if own:
        pos.append((rcam, 120, 300))
    for n, dx, dy in pos:
        n.setXYpos(x + dx, y + dy)
    return [n for n, _, _ in pos] + track


def export(g, what=None):
    """Boton Crear. Saca afuera lo elegido en 'sacar', en el mundo de la escena; lo registra para que la siga (_follow).
    La cámara va sin la escala del mundo: escalar una cámara no cambia su imagen."""
    what = what or g["sharp_export_what"].value()
    if what.startswith("Track"):
        made = export_track(g, bake="horneado" in what)
        _backdrop(made, "%s: %s" % (g.name(), what))
        return made
    job = _job(g)
    with g:
        cam, ax = nuke.toNode(job.get("cam", "")), nuke.toNode("SHARP_mundo")
        geo = _geo()
        proxy = (nuke.allNodes("ReadGeo2") or [None])[0]
    if cam is None or ax is None or geo is None:
        nuke.message("Primero aprieta Generar.")
        return []
    full = what.startswith(("Escena", "Setup de relight"))
    relight = what.startswith("Setup de relight")
    if relight and g.input(0) is None:
        nuke.message("Para el setup de relight, conecta el plate.")
        return []
    base = g.name()
    made = []
    with nuke.root():
        c = _clone(cam, base + "_cam1")
        _bake(c, ax, scale=False)
        c["label"].setValue("f%d" % job["frame"])
        made.append(c)
        gt = None
        if "splats" in what or full:
            gr = _clone(geo, base + "_splats1")
            if relight:  # copia con normales: sin ellas SplatRender ilumina en negro
                src, W = geo["file_path"].value(), g.input(0).width()
                f_px = cam["focal"].value() / cam["haperture"].value() * W
                dst = "%s_luz_%08x.ply" % (src[:-4], zlib.crc32(repr((src, os.path.getmtime(src), f_px, W)).encode()))
                gr["file_path"].setValue(dst if os.path.isfile(dst) else core.add_normals(src, dst, f_px, (W, g.input(0).height())))
                gr["label"].setValue("con normales")
            elif g["sharp_export_rec709"].value() if "sharp_export_rec709" in g.knobs() else False:
                ws = nuke.root()["workingSpaceLUT"].value().lower() if "workingSpaceLUT" in nuke.root().knobs() else ""
                gr["file_path"].setValue(core.preview_ply(geo["file_path"].value(), acescg="acescg" in ws or "ap1" in ws))
                gr["label"].setValue("Rec.709 previs")
            gt = nuke.nodes.GeoTransform()
            gt.setName(base + "_splats_xf1", uncollide=True)
            gt.setInput(0, gr)
            _bake(gt, ax)
            _proxy_tab(gr)
            made += [gr, gt]
        if ("proxy" in what or full) and proxy is not None:
            rg = _clone(proxy, base + "_proxy1")
            tg = nuke.nodes.TransformGeo()
            tg.setName(base + "_proxy_xf1", uncollide=True)
            tg.setInput(0, rg)
            _bake(tg, ax)
            made += [rg, tg]
        if full and g.input(0) is not None:
            hold = nuke.nodes.FrameHold(first_frame=job["frame"])
            hold.setInput(0, g.input(0))
            bg = nuke.nodes.Multiply(channels="rgba", value=0, label="bg")
            bg.setInput(0, hold)
            sr = nuke.nodes.SplatRender()
            sr.setName(base + "_render1", uncollide=True)
            sr.setInput(0, bg)
            sr.setInput(1, c)
            sr.setInput(2, gt)
            made += [hold, bg, sr]
            if relight:  # una luz de sol; su luz se suma al plate (la del plate ya está en el color)
                light = nuke.nodes.GeoDistantLight()
                light.setName(base + "_sol1", uncollide=True)
                light["rot_order"].setValue("ZXY")
                light["rotate"].setValue([-40, -35, 0])
                # sin sombra: los splats de SHARP se tapan a sí mismos (capas gruesas y ruidosas); medido en un plano
                # real: con sombra la calle recibía el 5 % de la luz, a rayas, y el umbral de inicio no tiene término medio
                light["slr_splat_shadow_strength"].setValue(0)
                light["inputs_exposure"].setValue(-1.6)  # con la intensidad de fábrica, una cara de frente recibía ~3 veces su color
                mg = nuke.nodes.GeoMerge()
                mg.setName(base + "_luces1", uncollide=True)
                mg.setInput(0, gt)
                mg.setInput(1, light)
                sr.setInput(2, mg)
                sr["relight_enable"].setValue(True)
                add = nuke.nodes.Merge2(operation="plus", label="luz nueva sobre el plate")
                add.setName(base + "_relight1", uncollide=True)
                add.setInput(0, hold)
                add.setInput(1, sr)
                made += [light, mg, add]
        # en columnas a la derecha del grupo, cada nodo bajo su entrada
        x0, y0 = g.xpos() + 200, g.ypos() - 150
        for i, n in enumerate(made):
            up = n.input(0) if n.inputs() and n.input(0) in made else None
            n.setXYpos(up.xpos() if up else x0 + 120 * i, up.ypos() + 70 if up else y0)
        if full:
            sr.setXYpos(gt.xpos(), gt.ypos() + 120)
        if relight:
            light.setXYpos(gt.xpos() + 130, gt.ypos())
            mg.setXYpos(gt.xpos(), gt.ypos() + 70)
            sr.setXYpos(gt.xpos(), mg.ypos() + 70)
            add.setXYpos(sr.xpos(), sr.ypos() + 70)
        if what.startswith("Setup de proyección") and g.input(0) is not None:
            made += _projection(g, job, cam, ax, c, tg if proxy is not None else None)
        _follow_add(g, [n for n in made if not n.name().startswith(base + "_track")])
        for n in nuke.selectedNodes():
            n.setSelected(False)
        for n in made:
            n.setSelected(True)
    _backdrop(made, "%s: %s" % (base, what))
    return made


def _backdrop(nodes, label):
    """Un backdrop detrás de lo que sacó Crear, con el nombre del setup. No sigue a la escena: no hace falta."""
    if not nodes:
        return None
    x0, y0 = min(n.xpos() for n in nodes) - 30, min(n.ypos() for n in nodes) - 60
    x1 = max(n.xpos() + (n.screenWidth() or 80) for n in nodes) + 30  # sin ventana, screenWidth da 0
    y1 = max(n.ypos() + (n.screenHeight() or 20) for n in nodes) + 30
    with nuke.root():
        prev = [b for b in nuke.allNodes("BackdropNode") if b["label"].value().startswith(label.split(":")[0] + ":")]
        dy = max([b.ypos() + int(b["bdheight"].value()) + 40 - y0 for b in prev] + [0])  # debajo de los setups anteriores
        for n in nodes:
            n.setXYpos(n.xpos(), n.ypos() + dy)
        y0, y1 = y0 + dy, y1 + dy
        bd = nuke.nodes.BackdropNode()
    for k, v in (("xpos", x0), ("ypos", y0), ("bdwidth", x1 - x0), ("bdheight", y1 - y0), ("label", label),
                 ("note_font_size", 20), ("tile_color", 0x3A5A40FF)):
        bd[k].setValue(v)  # Nuke ignora algunos argumentos del constructor: se asignan después
    return bd


# --- fotos de set ---------------------------------------------------------------------------------

PHOTO_FRAMES = 40  # cuadros del plate que acompañan a las fotos en COLMAP


def photos(g=None, files=None):
    """Menú 'SHARP Splat: fotos de set'. Coloca fotos de la locación (otra cámara, otro lente) en el mundo del track
    del nodo SHARP seleccionado, con COLMAP y sin mover el track, y arma un nodo SHARP por foto: mundo matchmove, la
    cámara que encontró COLMAP y sus puntos. Los genera; después se juntan con 'juntar seleccionados'."""
    g = g or next((n for n in nuke.selectedNodes("Group") if "sharp_job" in n.knobs()), None)
    cam = _through(g.input(1), "haperture") if g is not None else None
    if g is None or g.input(0) is None or cam is None or not _matchmove(g):
        nuke.message("Selecciona un nodo SHARP Splat en mundo matchmove (sin 'llevar el track al splat'), con el plate y\n"
                     "la cámara del track conectados: las fotos se colocan en el mundo del track.")
        return None
    if cam["focal"].isAnimated() or cam["haperture"].isAnimated():
        nuke.message("La cámara del track tiene el lente animado: COLMAP necesita uno fijo.")
        return None
    exe = colmap.find()
    if exe is None:
        nuke.message("No encontré COLMAP. Instálalo y agrégalo al PATH, o define SHARP_SPLAT_COLMAP con la ruta de colmap.exe.")
        return None
    files = files or nuke.getFilename("Fotos de set (elige varias)", " ".join("*" + e for e in colmap.PHOTO_EXT), multiple=True)
    files = [f for f in ([files] if isinstance(files, str) else files or []) if f.lower().endswith(colmap.PHOTO_EXT)]
    if not files:
        return None
    src = g.input(0)
    W, H = src.width(), src.height()
    first, last = int(src.firstFrame()), int(src.lastFrame())
    if last - first < 2:  # un STMap toma el rango de su ST-map (un cuadro): vale el del proyecto
        first, last = int(nuke.root().firstFrame()), int(nuke.root().lastFrame())
    if last - first < 2:
        nuke.message("El plate tiene un solo cuadro: COLMAP necesita varios cuadros del track.")
        return None
    step = max(1, (last - first) // (PHOTO_FRAMES - 1))
    job, (dest, _) = _job(g), _out_dir(g)
    base = dest or (os.path.dirname(job["ply"]) if job.get("ply") else os.path.join(tempfile.gettempdir(), "sharp_splat"))
    work = "%s/%s_fotos_%s" % (base.replace("\\", "/"), g.name(), time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(work + "/images")
    with nuke.root():  # los cuadros, como los ve SHARP (al formato) y en 8 bits para SIFT
        crop = nuke.nodes.Crop()
        crop["box"].setValue([0, 0, W, H])
        crop.setInput(0, src)
        w = nuke.nodes.Write(file=work + "/images/cuadro_####.jpg", file_type="jpeg", channels="rgb")
        w.setInput(0, crop)
        try:
            nuke.execute(w, first, last, step)
        finally:
            nuke.delete(w)
            nuke.delete(crop)
    frames = {"cuadro_%04d.jpg" % f: core.nuke_to_colmap(*core.cam_pose(cam["world_matrix"].valueAt(f)))
              for f in range(first, last + 1, step)}
    f_px = cam["focal"].value() / cam["haperture"].value() * W
    _status(g, "fotos de set: COLMAP con %d cuadros y %d fotos..." % (len(frames), len(files)))

    def work_():
        task = nuke.ProgressTask("SHARP Splat: fotos de set") if nuke.GUI else None

        def progress(frac, msg):
            if task:
                task.setProgress(int(frac * 100))
                task.setMessage(msg)

        try:
            res = colmap.place(exe, work, frames, (W, H), f_px, files, progress)
            return _photo_nodes(g, work, res) if not nuke.GUI else nuke.executeInMainThread(_photo_nodes, args=(g, work, res))
        except Exception as exc:
            msg = "Fotos de set: %s\nCarpeta de trabajo: %s" % (exc, work)
            if not nuke.GUI:
                raise RuntimeError(msg)
            nuke.executeInMainThread(nuke.message, args=(msg,))
        finally:
            del task

    if not nuke.GUI:  # sin ventana no hay bucle de eventos para el hilo
        return work_()
    threading.Thread(target=work_, daemon=True).start()
    return None


def _photo_nodes(g, work, res):
    """Hilo principal. Un nodo SHARP por foto colocada (Read de la foto sin distorsión + Camera3 de COLMAP), con los
    puntos de COLMAP en 'puntos' y los ajustes del nodo original, y los genera. Devuelve los nodos SHARP nuevos."""
    placed, points, left = res
    obj = work + "/puntos.obj"  # solo vértices: el nodo los lee del archivo (ReadGeo descarta un OBJ sin caras)
    with open(obj, "w") as f:
        f.writelines("v %.6f %.6f %.6f\n" % tuple(p) for p in points)
    made, new = [], []
    with nuke.root():
        pts = nuke.nodes.ReadGeo2()
        pts["file"].setValue(obj)
        pts.setName(g.name() + "_fotos_puntos", uncollide=True)
        pts.setXYpos(g.xpos() + 250, g.ypos() + 150)
        made.append(pts)
        for i, orig in enumerate(sorted(placed)):
            path, qt, (fx, fy, cx, cy), (w, h) = placed[orig]
            R, C = core.colmap_to_nuke(qt)
            x = g.xpos() + 400 + 150 * i
            rd = nuke.nodes.Read()
            rd["file"].setValue(path)
            for k in ("first", "last", "origfirst", "origlast"):
                rd[k].setValue(1)
            rd["label"].setValue(os.path.basename(orig))
            cam = nuke.nodes.Camera3()
            cam.setName("%s_foto%d_cam" % (g.name(), i + 1), uncollide=True)
            cam["rot_order"].setValue("ZXY")
            cam["rotate"].setValue(list(core.euler_zxy(R)))
            cam["translate"].setValue([float(v) for v in C])
            # shortcut: pixel cuadrado y centro óptico al medio (SIMPLE_RADIAL lo deja fijo ahí); SHARP también lo supone
            cam["haperture"].setValue(36.0)
            cam["vaperture"].setValue(36.0 * h / w)
            cam["focal"].setValue(fx * 36.0 / w)
            n = create(rd, show=False)
            n.setName("%s_foto%d" % (g.name(), i + 1), uncollide=True)
            n["sharp_frame"].setValue(1)
            n["sharp_world"].setValue(WORLDS[1])
            for k in ["sharp_" + s for s, _ in core.SETTINGS] + ["sharp_dir", "sharp_depth_fix"]:  # modo no: las fotos no traen alpha
                if k in g.knobs() and k in n.knobs():
                    n[k].setValue(g[k].value())
            n.setInput(1, cam)
            n.setInput(2, pts)
            for node, dy in ((rd, 150), (cam, 230), (n, 330)):
                node.setXYpos(x, g.ypos() + dy)
            made += [rd, cam, n]
            new.append(n)
        if g.input(2) is None:
            g.setInput(2, pts)  # el nodo del plate también toma la escala de estos puntos: todos quedan iguales
    _backdrop(made, "%s: fotos de set" % g.name())
    _status(g, "fotos de set: %d de %d colocadas%s" % (len(placed), len(placed) + len(left),
                                                       "; sin colocar: " + ", ".join(os.path.basename(f) for f in left) if left else ""))
    def chain(rest):  # de a uno: tres SHARP encolados a la vez botaron el worker de ComfyUI-Sharp (medido 2026-12-01)
        if rest:
            generate(rest[0], then=lambda: chain(rest[1:]))
    chain(new)
    return new
