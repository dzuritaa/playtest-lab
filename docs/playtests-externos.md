# Invita a jugadores con un enlace

El jugador abre el enlace, ve la tarea y el tiempo estimado, y entra al juego. Puede jugar sin compartir datos. Al volver a la página, puede responder dos preguntas. **El jugador no necesita una cuenta de Playtest Lab.**

Esta guía supone que tu equipo ya tiene un servidor HTTPS. Si solo quieres ensayar en tu computadora, empieza con la [prueba local](inicio-rapido.md). Un enlace a `127.0.0.1` abriría la computadora del jugador.

## 1. Crea una prueba privada

Entra al panel del equipo. Si está habilitado el registro, verifica tu correo en el mismo navegador y escribe el nombre del estudio y del juego. Si ya tienes cuenta, abre tu juego con permisos de mantenimiento.

- **Para probar el ejemplo**, pulsa **Preparar prueba de Unity**.
- **Para usar tu juego**, elige una pregunta en **¿Qué quieres averiguar?**. Por ejemplo, para medir el tiempo de una sala, conserva `section_enter` y `section_exit`. Ponle un nombre a la build, guarda y crea la ronda de prueba. Puedes dejar el identificador de exportación en blanco.

Revisa la etiqueta de datos y pulsa **Abrir ronda y habilitar envíos**. Mantén esta primera ronda para pruebas internas.

## 2. Conecta tu juego una vez

### Unity 6

Instala [el paquete](../packages/unity/README.md) desde `packages/unity/package.json`. Abre la escena inicial.

1. En el panel, pulsa **Conectar Unity o Godot → Generar token temporal**. Copia la dirección del servidor, el ID del proyecto y el token en **Tools → Playtest Lab**. Pulsa **Connect**. El token dura 15 minutos y es privado.
2. Elige la ronda de prueba y pulsa **Import into scene**. Si ya descargaste el JSON final, usa **Import final JSON instead** sin token.
3. En la pantalla de inicio, pulsa **Add consent screen**. Selecciona un objeto y un punto de control, pulsa **Add checkpoint to selection** y conecta `Reach()` al evento de tu juego. Repite para cada punto. Conecta `Playtest Actions → CompleteRun()` al final. Guarda la escena.
4. Prueba ambas opciones. Si rechazas compartir, el juego debe seguir funcionando. Si aceptas, llega al final, espera a que no queden envíos pendientes y busca los puntos de control y el cierre en **Revisar esta ronda**.

**Send synthetic test** sirve para comprobar el servidor. Genera una partida simulada sin ejecutar tu escena. Comprueba también el juego antes de enviarlo.

Para [Unity WebGL](../packages/unity/README.md#webgl), configura el origen HTTPS exacto de la página del juego y pide al operador que lo autorice.

### Godot 4 de escritorio

Para probar el [ejemplo](../packages/godot/README.md) sin instalar nada en otro proyecto, abre `packages/godot/project.godot`, importa la ronda desde el plugin (o guarda el JSON final como `packages/godot/playtest.json`) y pulsa **F5** para el recorrido con script o abre [components.tscn](../packages/godot/components.tscn) y pulsa **F6** para los componentes visuales. El proyecto de ejemplo ya trae activados el plugin y el autoload `PlaytestLab`.

1. Para instalar el [SDK](../packages/godot/addons/playtest_lab/README.md) (`0.2.0`) en tu juego, genera `dist/playtest-godot.zip` con `python scripts/build_godot_sdk.py` desde la raíz del repositorio y descomprímelo junto a `project.godot`, o copia `packages/godot/addons/playtest_lab` a la carpeta `addons` de tu proyecto.
2. Activa **Playtest Lab** en **Proyecto → Configuración del proyecto → Plugins** y abre **Proyecto → Herramientas → Playtest Lab**. Para cargar el archivo público descargado, pulsa **Import final JSON**.
3. Para conectar el editor sin descargar el archivo, elige **Conectar Unity o Godot → Generar token temporal** en el panel web. Revisa la dirección del servidor, copia la URL, el ID de proyecto y el token en Godot, pulsa **Connect**, elige una ronda abierta y pulsa **Import round**. El token dura 15 minutos. Godot lo guarda en memoria y lo borra al pulsar **Disconnect** o cerrar la ventana. También puedes invalidarlo de inmediato en el panel con **Revocar token del editor**. **Send synthetic test** crea una partida simulada en el servidor y solo funciona en rondas sintéticas con envíos habilitados.
4. Revisa el servidor, el tipo de ronda, la fecha de cierre y el código de la etiqueta antes de confirmar `res://playtest.json`. El plugin rechaza borradores y rondas cerradas. Incluye `playtest.json` en el filtro de archivos no-recurso de tu exportación de escritorio. Si vas a usar **Scene components** o quieres un cliente compartido entre escenas, pulsa **Add PlaytestLab autoload** (usa **Remove PlaytestLab autoload** antes de borrar el addon). Si creas tu propio cliente desde GDScript, puedes omitir ese paso.
5. Para comprobar los componentes visuales en el proyecto de ejemplo con una ronda sintética que incluya `intro`, `movement` y `finish`, abre [components.tscn](../packages/godot/components.tscn) y pulsa **F6**. Juega **Signal relay** una vez con **Play without sharing**. Pulsa **Signal sent / Play again**, elige **Share and play**, completa los tres pasos y espera hasta que el botón superior **Playtest** indique `Sent` (`Enviado`). En el informe debe aparecer una sola partida con cinco eventos.

#### Conecta tus escenas sin escribir código

Activa el autoload **PlaytestLab** en **Configuration**, importa una ronda final y abre una escena editable. Luego entra a **Proyecto → Herramientas → Playtest Lab → Scene components**. La pestaña usa el nodo que dejaste seleccionado antes de abrir la ventana.

1. Pulsa **Add consent screen**. En el Inspector puedes elegir **Language** (`Auto`, `English` o `Español`), activar o desactivar **Prompt On Start** y explicar observaciones propias del juego en **Observation Note**. Conecta la señal `play_requested` al inicio del juego para ambas opciones. La pantalla no pausa el árbol de escena. Si tu juego cambia de escena, conserva los controles en una interfaz persistente o agrega `PlaytestConsent` con **Prompt On Start** desactivado en las escenas siguientes.
2. Selecciona el nodo que dispara un checkpoint antes de abrir el plugin, elige su señal y un punto de control declarado, y pulsa **Add checkpoint** (por ejemplo `pressed` en un botón o `body_entered` en un área). Para `body_entered` y `area_entered`, usa **Actor Group** si quieres filtrar por un grupo como `player`. El SDK no guarda ni envía los argumentos de la señal.
3. Selecciona el nodo que termina la partida, elige su señal y el resultado (`completed`, `failed` o `abandoned`), y pulsa **Add run finish**. Si la misma señal registra el último checkpoint y el cierre, deja `PlaytestCheckpoint` encima de `PlaytestFinish` en el árbol. El SDK no deduce cierres por cambiar de escena o cerrar el juego.
4. Conecta tu botón de reinicio a `PlaytestConsent.prompt()`, guarda la escena y prueba ambas opciones. Desde el botón **Playtest** en la esquina superior izquierda se ve el estado de los envíos y se puede consultar el ID de borrado, exportar el registro local o dejar de compartir y borrar la sesión. Si el jugador ya compartió una partida y quiere pasar a modo privado, primero guarda su ID o exportación y luego detiene el envío antes de iniciar la siguiente partida.

**En Godot y Unity WebGL**, los envíos pendientes se pierden al cerrar porque la cola se guarda en memoria. Espera la confirmación de envío y guarda el ID de borrado antes de salir.

## 3. Prepara la versión para jugadores

Pulsa **Crear una ronda con personas**. Define la duración y, si aparece, el cupo. Cada identificador distinto que comparte datos ocupa una plaza. Una misma persona puede usar varios identificadores.

En un proyecto Cloud revisa la etiqueta pública, el contacto de borrado y las opciones para dejar de compartir. Confirma y abre la ronda. En una instalación administrada, pide al operador que la abra.

**Importa la configuración final de la ronda con personas, guarda la escena y vuelve a compilar.** Si envías la versión de prueba, los datos llegarán a la ronda anterior. Usa un texto de consentimiento que tus jugadores entiendan. Las escenas de ejemplo de Unity y Godot están en inglés. En Godot, el componente `PlaytestConsent` permite elegir **Español** (o **Auto**) y escribir **Observation Note** en el idioma del jugador.

## 4. Comparte solo la invitación

1. Pulsa **Administrar invitación**. Escribe una tarea breve, una duración y los controles. Por ejemplo, «Llega al faro. Muévete con las flechas. Reserva 10 minutos».
2. Pega la URL HTTPS donde se juega o descarga la versión, por ejemplo una página de itch.io. Si el operador habilitó los ZIP privados, también puedes subir uno y elegirlo como destino. La portada PNG es opcional.
3. Pulsa **Crear enlace de invitación**. Ábrelo en una ventana privada, comprueba el destino y pulsa **Copiar enlace de invitación**. Comparte únicamente ese enlace. Enviar la encuesta durante la revisión cuenta como una respuesta.

Cualquiera que reciba el enlace puede reenviarlo. **Revocar enlace** lo invalida y conserva los totales. **Pausar envíos** también detiene la recepción de datos del juego. Ninguna de estas acciones borra copias ya descargadas ni una página externa.

## 5. Decide qué cambiar

En **Revisar esta ronda** mira primero cuántas partidas tienen un cierre y cuántas tienen huecos. Luego revisa los puntos de control y los resultados de la encuesta. Si ocho partidas llegaron a la sala y solo cuatro registraron la salida, averigua qué pasó antes de cambiar la dificultad. Un registro incompleto también puede explicar la diferencia.

La encuesta guarda totales por opción sin asociarlos a partidas. Los filtros de telemetría no cambian esos totales. Para evaluar una mejora, crea otra build y otra ronda con la misma tarea. En **Comparar builds** elige la ronda anterior. Solo aparecen rondas del mismo tipo y proyecto.

[Configuración del servidor Cloud](cloud.md) · [Límites de invitaciones y archivos](invitations.md)
