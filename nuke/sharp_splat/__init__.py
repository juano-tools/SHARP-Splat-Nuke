"""SHARP Splat para Nuke 17: un cuadro del plate -> Gaussian splats HDR (SHARP-HDR en ComfyUI)."""

__version__ = "0.12.0"


def register():
    import nuke
    if nuke.NUKE_VERSION_MAJOR < 17:  # SplatRender y GeoReference existen desde Nuke 17
        return
    import os
    nuke.pluginAddPath(os.path.dirname(__file__))  # para que Nuke encuentre sharp_splat.png por nombre
    nuke.menu("Nodes").addCommand("3D/SHARP Splat", "import sharp_splat.node as n; n.create()", icon="sharp_splat.png")
    nuke.menu("Nodes").addCommand("3D/SHARP Splat: juntar seleccionados", "import sharp_splat.node as n; n.merge()",
                                  icon="sharp_splat.png")
    nuke.menu("Nodes").addCommand("3D/SHARP Splat: survey al CameraTracker", "import sharp_splat.node as n; n.survey()",
                                  icon="sharp_splat.png")
    nuke.menu("Nodes").addCommand("3D/SHARP Splat: fotos de set", "import sharp_splat.node as n; n.photos()",
                                  icon="sharp_splat.png")
    nuke.addKnobChanged(_shape_changed, nodeClass="FieldShape")  # recorte y matte con forma siguen a la FieldShape


def _shape_changed():
    from . import node
    node.shape_changed()
