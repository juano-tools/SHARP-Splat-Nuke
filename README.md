# SHARP Splat para Nuke

Convierte un cuadro de un plate en una escena 3D de Gaussian splats, en HDR y en metros, lista para renderizar desde otra cámara en Nuke 17. Usa [SHARP](https://github.com/apple/ml-sharp) en ComfyUI, a través de [ComfyUI-SHARP-HDR](https://github.com/metalrahul/ComfyUI-SHARP-HDR) de metalrahul (ver *Créditos*).

Para un recorrido paso a paso con un plano de ejemplo, mira el [tutorial](TUTORIAL.md).

Sirve para mover un poco la cámara sobre un plano fijo (parallax, pequeños dolly o reencuadres), para tener una referencia 3D del set o para proyectar.

## Qué necesitas

- **Nuke 17 o más nuevo** (NukeX). SplatRender no existe en versiones anteriores.
- **ComfyUI instalado en el mismo PC**: Comfy Desktop o ComfyUI portable. No hace falta abrirlo. Al apretar Generar, si está cerrado, el nodo lo abre sin ventana, con la misma configuración que usa Comfy Desktop (la primera vez tarda cerca de un minuto), y lo cierra al cerrar Nuke. Si ya está abierto, lo usa.
  - Las instalaciones de Comfy Desktop (la app actual y la anterior) las encuentra solo. Para un ComfyUI portable o manual que Comfy Desktop no conoce, define la variable de entorno `SHARP_SPLAT_COMFYUI_DIR` con su carpeta (por ejemplo, `D:\ComfyUI_windows_portable`).
  - Si tu ComfyUI ya abierto usa una dirección distinta de los puertos 8000 u 8188, defínela en `SHARP_SPLAT_COMFYUI_URL` (por ejemplo, `http://127.0.0.1:8190`).
- **En ComfyUI**, estos tres paquetes de nodos (se instalan con ComfyUI Manager):
  - `ComfyUI-Sharp` (Pozzetti)
  - `ComfyUI-SHARP-HDR` (metalrahul)
  - `ComfyUI-HQ-Image-Save` (para leer EXR)
- **GPU NVIDIA con 10 GB de VRAM o más.** SHARP ocupa unos 9 GB.
- **Solo para fotos de set: [COLMAP](https://colmap.github.io/)** (4.x). El nodo lo busca en la variable de entorno `SHARP_SPLAT_COLMAP` (la ruta de `colmap.exe`), en el PATH y en la instalación de AutoLens en `.nuke`.

La primera vez, ComfyUI-Sharp baja el modelo (2,8 GB). Desde la segunda vez, cada cuadro tarda unos 5 segundos.

## Instalar

1. Doble clic en `instalar.bat`.
2. El instalador copia el plugin a tu `.nuke`, agrega el menú y revisa si tienes Nuke 17. Si ComfyUI está abierto, también revisa sus nodos. Si falta algo, te lo dice en amarillo.
3. Abre Nuke 17.

Para quitarlo, usa `desinstalar.bat`.

## Usar

1. Selecciona el plate y crea el nodo desde **Nodes > 3D > SHARP Splat**. Queda conectado a la entrada `plate`.
2. Revisa el **focal** y el **ancho sensor** (el filmback: el ancho, en mm, del área del sensor que corresponde al cuadro completo). El nodo los llena si vienen en la metadata de cámara del plate. Lo que no viene queda en 0 y lo tienes que escribir. La línea `metadata` dice qué encontró y qué falta. **Si estos dos valores están mal, la escena sale deformada y con la escala equivocada.**
3. Elige el **cuadro** (por defecto, el cuadro en que creaste el nodo) y aprieta **Generar**.
4. La salida del nodo es el render de los splats. Desde la cámara original tiene que calzar con el plate.

### Sacar la escena del nodo

En **sacar**, elige qué quieres y aprieta **Crear**, como en el Export del CameraTracker:

- **Cámara**
- **Cámara + splats**: un GeoReference con el PLY y un GeoTransform.
- **Cámara + proxy**: la cámara y la malla proxy (ReadGeo y TransformGeo), sin los splats.
- **Setup de proyección (proxy + card)**: el plate del cuadro proyectado con la cámara de SHARP (FrameHold + Project3D) sobre la malla proxy, sobre las cards que hiciste con **Nueva card** (copiadas como Card2) y sobre una card de fondo a la distancia mediana de los splats, que tapa los hoyos. Todo va a un ScanlineRender. Renderiza con lo que tengas conectado en la entrada **cam**; si no hay nada, crea una copia de la cámara para que la animes. La cámara del proyector no se anima.
- **Setup de relight (luz sobre los splats)**: los splats con normales, una luz de sol y un SplatRender con relight, sumado al plate del cuadro generado. Ver [Setup de relight](#setup-de-relight).
- **Track en el mundo del splat** y **Track horneado en el mundo del splat**: ver [El track en el mundo del splat](#el-track-en-el-mundo-del-splat).
- **Escena completa (con SplatRender)**: todo lo anterior, ya conectado a un SplatRender propio.

Cada cosa que sacas queda en su propio backdrop, con el nombre del nodo y del setup; si sacas varias, se ordenan una debajo de otra.

Lo que sale queda en el mundo de la escena y la sigue: si después cambias **nivelar piso**, **altura cámara**, **girar**, **mover**, **escala ×** o el mundo, el nodo mueve junto la cámara, los splats, el proxy, el setup de proyección y las cards de **Nueva card**. No hay expresiones ni padres: son valores normales que el nodo actualiza, así que puedes editarlos, combinarlos o borrarlos. Lo que animes o enlaces tú queda quieto, igual que *Track horneado*. Al volver a Generar, lo que sacaste antes deja de seguir a la escena.

Si en el viewer 3D los splats se ven muy oscuros, marca **splats en Rec.709 (previs)** antes de apretar Crear: los splats que salen usan una copia del PLY con el color convertido a Rec.709 de pantalla. Es solo para mirar: ese color ya no es lineal y no sirve para render.

### Setup de relight

Los PLY de SHARP no traen normales, y sin ellas el relight de SplatRender sale negro. *Setup de relight* escribe una copia del PLY (`_luz_`) con las normales de la superficie que ve la cámara de SHARP, y arma: los splats con su GeoTransform, una GeoDistantLight (el sol), un GeoMerge, un SplatRender con **Enable Relighting** y un Merge (plus) que suma esa luz al plate del cuadro generado. Gira la luz para cambiar de dónde viene; agrega GeoSphereLight o GeoDiskLight al GeoMerge para más luces. La luz sigue a la escena como el resto de lo que sacas.

- Solo **suma** luz: la luz del plate ya está pintada en el color de los splats y no se puede quitar. Por lo mismo, una superficie clara recibe más luz nueva que una oscura.
- Viene **sin sombras**: con los splats de SHARP, cada superficie es una capa gruesa y ruidosa que se tapa a sí misma, y la sombra de SplatRender oscurece todo a rayas. Si la subes en la luz (Splat Shadow Strength), revisa el resultado.
- Las normales salen de lo que la cámara de SHARP ve de frente; lo escondido detrás de un objeto toma la normal de lo que tiene delante.
- El render es desde la cámara del cuadro generado. Para todo el plano, conecta tu cámara del track al SplatRender y el plate animado al Merge.

### Ver desde otra cámara

Saca la **Cámara**, duplícala o anímala y conéctala a la entrada `cam`. Mientras `cam` tenga algo conectado, el nodo renderiza desde esa cámara. Los movimientos chicos se ven bien; si la cámara se aleja mucho, aparece lo que el plate nunca mostró (estirado o vacío).

### Escena nivelada y en metros

Con **nivelar piso** marcado (viene así), el nodo busca el piso bajo la cámara, lo deja horizontal en Y = 0 y pone el origen justo debajo de la cámara. La línea `estado` muestra la altura de la cámara y su inclinación.

SHARP ya entrega metros si el focal y el ancho de sensor son los reales. Si conoces la altura real de la cámara, escríbela en **altura cámara (m)** y la escena se escala para que calce. El render desde la cámara original no cambia con ninguna de las dos opciones.

En planos sin piso bajo la cámara (cenitales, primeros planos), la nivelación no lo encuentra y la escena queda como la entrega SHARP.

Para corregir a mano usa **girar escena (°)** y **mover escena (m)**, que se suman a la nivelación. En el giro, X corrige el tilt, Z el roll e Y gira la escena sobre el eje vertical (por ejemplo, para alinear una calle con Z). También sirven con **nivelar piso** desmarcado, para orientar todo a mano. Mover estos controles no cambia el render desde la cámara de SHARP, porque la cámara se mueve con la escena.

### En el mundo de un matchmove

Si el plano ya tiene un camera track (de Nuke o de otro programa), el splat se puede poner en ese mundo. Sirve para parches de clean plate o DMP de un cuadro que siguen el movimiento de todo el plano con parallax.

1. Conecta la cámara del track a la entrada `cam` y, si tienes, la nube de puntos del track a la entrada `puntos`: un PointCloudGenerator, un ReadGeo o GeoReference con la nube exportada (OBJ, PLY, Alembic, FBX) o cualquier nodo 3D.
2. En **mundo**, elige *matchmove*. El focal y el ancho de sensor se toman de la cámara del track en el cuadro elegido.
3. Aprieta **Generar**.

La cámara de SHARP queda donde está la del track en ese cuadro, así que ahí la imagen calza exacto. Lo que falta es la escala, que el nodo calcula así:

- **Con puntos**: compara la distancia de cada punto del track con la de los splats en el mismo píxel y toma la mediana. La línea `estado` dice cuántos puntos usó y su dispersión: con un buen track queda bajo 5 %.
- **Sin puntos**: usa el piso. Divide la altura de la cámara del track sobre Y = 0 por la altura de la cámara de SHARP sobre su piso. Solo sirve si el track tiene el piso en Y = 0. La línea `estado` muestra cuántos grados hay entre el piso de SHARP y el del track: si el número es grande, el track no tiene el piso en Y = 0 o SHARP no encontró bien el suyo.

**escala ×** multiplica la escala calculada. Escala desde la cámara: en el cuadro generado la imagen no cambia, cambia el parallax en el resto del plano. En este modo no se usan **nivelar piso**, **altura cámara**, **girar** ni **mover**.

**ajustar profundidad a los puntos** (viene marcado) corrige además la profundidad de SHARP por zonas para que calce con los puntos del track: SHARP adivina la profundidad desde una sola imagen y, aun con la escala bien, cada zona se desvía unos puntos porcentuales. El nodo mueve cada splat a lo largo de su rayo, así que en el cuadro generado la imagen no cambia y mejora el parallax en el resto del plano (y al juntar varios). Usa una copia del PLY (`_prof_`); el original no se toca. La línea `estado` muestra cuánto quedó (por ejemplo, `dispersión 4.9 %, ajustada a 2.3 %`). Si los puntos ya calzan, no corrige nada. Necesita puntos en `puntos`: con la escala por el piso no hay qué ajustar.

El SplatRender del nodo renderiza con la cámara del track, así que la salida del nodo ya sigue el movimiento del plano. Para proyectar el plate (o un DMP pintado sobre ese cuadro), usa **sacar** → *Setup de proyección*: el proyector queda congelado en el cuadro generado y el render usa la cámara del track.

**Distorsión de lente.** SHARP y el track suponen un lente sin distorsión. Quítala antes de la entrada `plate`, con lo que venga del track (LensDistortion, STMap con el ST-map de undistort, el nodo del programa de tracking), y vuelve a ponerla después del render. Sin datos de distorsión funciona igual, con algo de error en las orillas del cuadro. La grilla de la card se ve solo en el cuadro generado, que es donde la cámara del track coincide con la de SHARP.

### El track en el mundo del splat

Es el camino inverso al anterior: la escena del splat se queda nivelada, en metros y con el piso en Y = 0, y el track viene a ella. Sirve cuando el track no está a escala ni orientado, o cuando quieres girar y mover todo junto. No hay que emparentar nada: en `cam` y `puntos` va siempre el track original, tal como sale del tracker.

1. Conecta la cámara del track en `cam` y, si tienes, su nube en `puntos`.
2. En **mundo**, elige *matchmove* y marca **llevar el track al splat**. Aparecen **nivelar piso**, **altura cámara**, **girar** y **mover**.
3. Aprieta **Generar**. La línea `estado` muestra la nivelación y cuánto se escala el track (`track × N`).

La salida del nodo es la misma que en *matchmove*: renderiza con la cámara del track en todo el plano. Lo que cambia es el mundo de lo que sacas con **Crear**: cámara, splats, proxy, cards y setup de proyección salen en el mundo nivelado. El setup de proyección renderiza con el track ya llevado a ese mundo.

Para tener el track afuera, en **sacar**:

- *Track en el mundo del splat*: un Axis (`<nodo>_track1`), una copia de la cámara del track colgada de él y la geometría de `puntos` con un TransformGeo enlazado al mismo Axis. El Axis se actualiza solo cuando cambias **nivelar piso**, **altura cámara**, **girar**, **mover** o **escala ×**. La copia toma los knobs de la cámara, no su padre: si tu cámara del track cuelga de otro nodo, usa el horneado.
- *Track horneado en el mundo del splat*: una copia de la cámara con una llave por cuadro y la geometría de `puntos` con un transform de valores fijos, sin nada enlazado.

### Juntar varios splats

Selecciona dos o más nodos SHARP Splat ya generados y elige **Nodes > 3D > SHARP Splat: juntar seleccionados**. Sale un GeoReference (`SHARP_juntos1`) con un solo PLY que tiene los splats de todos, cada uno en su mundo y con su recorte. No lleva transform, porque los splats ya están en su lugar: conéctalo directo a un SplatRender.

Para que calcen entre sí, los nodos tienen que compartir mundo. Lo normal es que todos estén en modo *matchmove* con cámaras del mismo track, o de tracks resueltos en la misma escena (otros cuadros del plano, cámaras testigo, otros planos del mismo set).

Cada splat completa lo que los otros no ven. Lo que ve una sola cámara (fuera del cuadro de las otras o tapado para ellas) queda. Donde dos cámaras ven la misma superficie, queda solo la de la cámara que la ve más cerca, para que no salga doble. Lo que SHARP inventa detrás de un objeto sale si otra cámara ve esa zona de frente.

En la pestaña **juntar** del GeoReference, **tolerancia (%)** es la diferencia de profundidad hasta la que dos splats cuentan como la misma superficie (viene en 10). Súbela si quedan superficies dobles y bájala si se pierden objetos cerca de una pared. **volver a juntar** rehace el PLY con los mismos nodos, en su estado actual. El label dice cuántos repetidos salieron.

Juntar rellena lo que a cada uno le falta, pero cada cuadro de SHARP es una predicción aparte y sus profundidades no coinciden del todo (un 3-6 % aun con la escala de un track). En lo que ven varios queda una costura: para renderizar cerca de una de las cámaras, ese splat solo se ve mejor que juntar. Sirve más cuando las cámaras ven cosas distintas, como un contraplano, una cámara testigo u otro ángulo del set. Lo que se mueve entre un cuadro y otro (autos, gente) queda duplicado: recórtalo o aíslalo antes de juntar.

### Fotos de set

Para sumar fotos de la locación que no son de la cámara del plano (otro lente, otros ángulos, por ejemplo las stills que se sacan en el set) y completar lo que el plano no ve. Selecciona un nodo SHARP Splat en mundo *matchmove* (sin **llevar el track al splat**), con el plate y la cámara del track conectados, y elige **Nodes > 3D > SHARP Splat: fotos de set**. Elige las fotos (JPG, PNG o TIFF; varias a la vez).

1. El nodo exporta unos 40 cuadros del plate con la pose de la cámara del track.
2. COLMAP busca puntos en común entre los cuadros y las fotos, triangula puntos desde las cámaras del track sin moverlas, coloca cada foto en el mundo del track (pose y focal) y le quita la distorsión. Si COLMAP intenta mover el track o cambiar su lente, el resultado se descarta. Tarda unos minutos.
3. Por cada foto colocada sale, dentro de un backdrop, un Read de la foto sin distorsión, una Camera3 con la pose de COLMAP y un nodo SHARP Splat en mundo *matchmove* con los mismos ajustes del original. Todos usan en `puntos` los puntos de COLMAP (`<nodo>_fotos_puntos`), que son más densos que los del CameraTracker. Si el nodo original no tenía nada en `puntos`, también los recibe, para que todos tomen la escala de los mismos puntos.
4. Los nodos nuevos se generan solos, uno tras otro. Después, selecciónalos junto al original y usa **juntar seleccionados**.

El paso a paso, desde el nodo del plate hasta el render, está en el [tutorial](TUTORIAL.md#11-variante-sumar-fotos-de-set).

Las fotos tienen que compartir bastante con el plano: COLMAP coloca solo las que puede amarrar a los cuadros, y la línea `estado` del nodo original dice cuáles quedaron fuera. Cada foto lleva su propia cámara para COLMAP, así que pueden ser de cámaras y lentes distintos, con zoom o recortadas. La exposición de cada foto no se iguala con la del plate (las fotos son SDR): corrígela en el Read antes de Generar si hace falta. La gente y el equipo que salgan en las fotos quedan en los splats: recórtalos con la caja o con una forma.

### Proxy para el viewer 3D

Un cuadro de SHARP trae alrededor de 1,2 millones de splats, y al juntar se multiplican: el viewer 3D se pone lento. Los GeoReference de splats que salen de **Crear** y de **juntar seleccionados** tienen una pestaña **proxy**: **usar proxy** cambia el PLY por una copia liviana con los splats más visibles (opacidad × área), de **splats** cantidad (viene en 300 mil; con 100 mil se pierde el detalle más fino). El render también usa el proxy: desmárcalo para el render final. La copia (`_proxy_<código>.ply`) se borra sola cuando ya nadie la usa.

### Survey para el CameraTracker

Para darle a un CameraTracker la escala y la orientación del splat. Selecciona un nodo SHARP Splat ya generado (mundo *splat*, o *matchmove* con **llevar el track al splat**) y un CameraTracker con user tracks, y elige **Nodes > 3D > SHARP Splat: survey al CameraTracker**. Cada user track que se ve en el cuadro generado recibe como survey (columnas s, X, Y, Z) la posición de la superficie que tiene debajo en el splat. Después aprieta **Solve**: la cámara queda en el mundo del splat, nivelada, en metros y con el origen bajo la cámara del cuadro generado. La transformación de la pestaña Scene vuelve a cero, porque el survey ya pone el mundo.

El nodo y el CameraTracker tienen que ver la misma imagen, con la misma distorsión; si no, el survey queda corrido (el nodo avisa si vienen de nodos distintos). Si tienes una medida del set, aplícala antes con **fijar escala**.

El survey le impone al solve la profundidad de SHARP, que se desvía unos puntos porcentuales: en una prueba sobre un plano que ya resolvía bien, el error del solve subió de 1,1 a 3,6 px. Sirve para planos que no resuelven solos (poco parallax, casi nodales). Si el track ya resuelve bien, es mejor resolver sin survey y usar **llevar el track al splat**, que no toca el solve.

### Recortar y matte con una forma

SHARP a veces manda splats al infinito, sobre todo en luces quemadas (un difusor blanco en el techo) o en el cielo. En la sección **recortar y matte**, marca **recortar**: se borran los splats que quedan fuera de la **caja (m)**. La primera vez la caja se ajusta sola a la escena, con los splats que están a menos de 3 veces la distancia mediana a la cámara. **ajustar a la escena** la vuelve a poner así.

La caja está en metros del mundo nivelado (piso en Y = 0, la cámara mira hacia -Z): mínimo y máximo en X, Y y Z. Si giras o mueves la escena, la caja se queda fija en el mundo y cambia lo que queda dentro. Al lado de la caja aparece cuántos splats quedan.

El recorte escribe una copia del PLY (`..._crop_<código>.ply`, junto al original) y el nodo la usa en vez del original. Cada caja tiene su propia copia: lo que sacas con **Crear** se queda con la que tenía, aunque después cambies la caja. Mientras arrastras la caja, el recorte espera a que la sueltes. Las copias que ya no usa ningún nodo se borran solas.

Con **con: forma**, el recorte usa una **FieldShape** de Nuke 17 conectada a la entrada `forma` del nodo, en vez de la caja: esfera, elipsoide, caja girada, cilindro, cono, toro, cápsula (*line segment*) o plano. Va en el mismo mundo que la caja y se mueve con sus controles en el viewer 3D. Quedan los splats con el centro dentro de la forma, igual que lo que borraría un GeoDeletePoints con esa FieldShape.

**matte de la forma en el alpha** cambia el alpha de la salida por el matte de lo que encierra la forma, visto por la misma cámara que el render: una copia de los splats en blanco dentro de la forma y negro opaco fuera (`_matte_<código>.ply`). Así el matte respeta la oclusión de la escena (lo que está delante de la forma la tapa) y tiene bordes suaves. El rgb no cambia. Sirve, por ejemplo, para aislar un objeto del set a lo largo de todo el plano con la cámara del track. Al mover la forma, el recorte y el matte se rehacen solos; una forma animada se lee en el cuadro actual. Los nodos creados antes de la 0.12 no tienen la entrada `forma`: crea uno nuevo.

### Cards sobre una superficie

En la sección **card sobre una superficie**, aprieta **Nueva card**: se crea afuera un GeoCard pegado a la superficie bajo el **punto**. Con el panel del nodo abierto, arrastra el punto en el viewer (sobre una pared, el piso o un letrero) y la card lo sigue: queda sobre esa superficie y orientada con ella. En paredes, el borde de abajo queda horizontal. Una **grilla** dibujada sobre la salida del nodo muestra dónde queda la card (se apaga con **ver grilla**).

- **radio de lectura (px)**: de cuánta superficie alrededor del punto se lee la orientación. Más grande es más estable; para objetos chicos (un letrero, un marco) conviene achicarlo hasta que cubra solo el objeto.
- **tamaño (m)**: ancho y alto de la card. Al crearla, el nodo le da un tamaño que cubre el radio.
- **girar en el plano (°)**: gira la card sobre su superficie.
- **enderezar** (viene marcado): en el mundo nivelado, las paredes quedan exactamente verticales y los pisos exactamente horizontales. Quita el cabeceo que deja el ruido de profundidad. Desmárcalo para superficies inclinadas, como la carrocería de un auto.

La orientación sale de la superficie visible bajo el punto (la capa de adelante de los splats), así que un objeto que tapa a otro gana aunque sea más chico. Si el punto cae en un borde entre dos superficies, la card se pega a la de adelante. El label de la card muestra su tamaño y a qué distancia está. La última card creada es la que sigue al punto; con otra **Nueva card**, la anterior queda fija.

La grilla solo se dibuja cuando el nodo renderiza desde la cámara de SHARP; con otra cámara en `cam`, se apaga.

### Medidas del set

Para fijar o comprobar la escala con algo que mediste en el set: la distancia entre dos puntos que se ven en el plate o el tamaño de un objeto (sus dos extremos). En la sección **medidas del set**, con el panel abierto, arrastra **punto A** y **punto B** en el viewer hasta los dos extremos y escribe **medida real (m)**. La línea **en la escena** muestra cuánto mide A-B sobre los splats y cuántas veces cabe en la medida real. **fijar escala** cambia **altura cámara** para que A-B mida lo medido; el render desde la cámara original no cambia.

Cada extremo se lee en la superficie visible bajo el punto (la capa de adelante), así que en el borde de un objeto queda sobre el objeto. Para fijar la escala hace falta el piso nivelado. Con mundo *matchmove* la escala la pone el track: la medida sale en las unidades del track y sirve para comprobarlo. Para fijarla con la medida, marca **llevar el track al splat**. La altura de la cámara se escribe directo en **altura cámara (m)**.

### Aislar un objeto

En **modo**, elige *Aislar objeto (alpha)*: SHARP usa el alpha del plate y solo genera lo que está dentro. Sus ajustes aparecen justo debajo de **modo**: **umbral alpha**, **achicar borde** y **quitar negros** a la vista, y el resto en *más ajustes del aislado*. Los objetos aislados quedan como cartones delgados si los miras de lado.

### Ajustes de SHARP

**malla proxy** (crear y resolución) está arriba, junto a modo y mundo; los de aislar objeto aparecen bajo **modo** cuando lo eliges, y opacidad, tamaño y nitidez están plegados en *ajustes de los splats*. Cada uno tiene una descripción al dejar el mouse encima. Por dentro conservan el nombre de ComfyUI-SHARP-HDR. Después de cambiarlos, aprieta **Generar** otra vez.

## Créditos

Este paquete es solo la parte de Nuke. El trabajo de fondo es de:

- [ComfyUI-SHARP-HDR](https://github.com/metalrahul/ComfyUI-SHARP-HDR), de metalrahul: los splats en HDR, el PLY y la escena para Nuke que este nodo arma por dentro.
- [ComfyUI-Sharp](https://github.com/PozzettiAndrea/ComfyUI-Sharp), de PozzettiAndrea: SHARP en ComfyUI.
- [SHARP](https://github.com/apple/ml-sharp), de Apple: el modelo.
- [ComfyUI-HQ-Image-Save](https://github.com/spacepxl/ComfyUI-HQ-Image-Save), de spacepxl: la lectura del EXR.
- [DBS_SplatTrain](https://github.com/dborrull/DBS_SplatTrain), de David Borrull (MIT): el método para colocar fotos de set con COLMAP sin mover el track, el test de dentro de las formas de FieldShape, la idea del matte con splats y el criterio del proxy.
- [COLMAP](https://colmap.github.io/): coloca las fotos de set.

## Dónde quedan los archivos

- Cada **Generar** deja una versión en la **carpeta** del nodo, con solo lo que el nodo usa: los splats (PLY, unos 65 MB en UHD), la malla proxy y la cámara. Si la carpeta está vacía, usa `output\sharp_splat\<nombre del script>` de ComfyUI. Lo demás que escribe SHARP (el PLY crudo, el preview y el plate reescrito) se borra al terminar.
- Al recortar se agrega una copia del PLY por cada caja o forma; el matte y el proxy también son copias (`_matte_`, `_proxy_`). Las que ya nadie usa se borran solas.
- **fotos de set** deja una carpeta `<nodo>_fotos_<fecha>` junto a las versiones del nodo, con las fotos sin distorsión, los puntos (`puntos.obj`), los modelos de COLMAP y su log (`colmap.log`). Los cuadros exportados se borran al terminar.
- El cuadro que se le pasa a SHARP va a `%TEMP%\sharp_splat\` y se borra al terminar.
- Junto a **limpiar** se ve cuántas versiones de ese nodo hay en disco y cuánto pesan. **limpiar** borra las viejas que ningún nodo del script usa, después de preguntar. Se conservan la actual y las que usan nodos sacados con **Crear**. Solo toca las versiones que generó ese mismo nodo.
- No pongas la carpeta en un disco que se sube solo a la nube: cada versión pesa lo suyo.

## Problemas conocidos

- **No se puede cancelar a mitad.** Cancelar el /interrupt de ComfyUI deja colgado al worker de ComfyUI-Sharp. Cada corrida dura unos 5 segundos, así que hay que esperar que termine.
- Si una corrida queda "calculando..." para siempre, cierra y vuelve a abrir Nuke: si el nodo abrió ComfyUI, se cierra con Nuke y se vuelve a abrir al apretar Generar. Si lo abriste tú, reinícialo.
- Si ComfyUI no abre, el error muestra la ruta de su log (`sharp_splat_comfyui.log`, en la carpeta temporal de Windows).
- Si alguien abre el script sin el plugin instalado, el nodo sigue renderizando con la última versión, pero los botones no funcionan.

## Roadmap

- **Elegir puntos del splat:** marcar puntos en el viewer para pegar ahí luces y objetos.
- **Splat por cuadro con escala estable:** para lo que se mueve, sacar un splat en cada cuadro y fijar su escala con tracks 2D (CoTracker3 o MegaFlow) en vez de un depth de video, que se desliza cuando algo pasa pegado a la cámara y no recupera la escala. Así funciona también en planos sin solve de cámara. Si además la forma cambia entre cuadros, corregir por zonas con un mapa de escala sacado de los tracks, no con un solo número por cuadro.

## Para desarrolladores

- `nuke/sharp_splat/core.py`: lo que no depende de Nuke (metadata, workflow, PLY, piso).
- `nuke/sharp_splat/node.py`: el Group y sus botones.
- `nuke/sharp_splat/comfy.py`: el cliente de ComfyUI (encola el workflow y espera el resultado).
- `nuke/sharp_splat/colmap.py`: fotos de set con COLMAP.
- `python tests/test_core.py`: pruebas sin Nuke (necesitan numpy).
- `python tests/colmap_test.py <carpeta>`: COLMAP coloca fotos de una sala sintética en el mundo de un track conocido.
- `Nuke17.1.exe -i -t --nukex tests/nuke_node_test.py <plate.####.exr> <cuadro> <focal> <carpeta>`: flujo completo con ComfyUI y la GPU.

## Licencia

MIT (ver [LICENSE](LICENSE)). Cubre el código de este paquete; SHARP, ComfyUI y los nodos de la sección Créditos tienen sus propias licencias.
