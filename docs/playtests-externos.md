# Invita a jugadores con un enlace

El jugador abre el enlace, ve la tarea y el tiempo estimado, y entra al juego. Puede jugar sin compartir datos. Al volver a la página, puede responder dos preguntas. **El jugador no necesita una cuenta de Playtest Lab.**

Esta guía supone que tu equipo ya tiene un servidor HTTPS. Si solo quieres ensayar en tu computadora, empieza con la [prueba local](inicio-rapido.md). Un enlace a `127.0.0.1` abriría la computadora del jugador.

## 1. Crea una prueba privada

Entra al panel del equipo. Si está habilitado el registro, verifica tu correo en el mismo navegador y escribe el nombre del estudio y del juego. Si ya tienes cuenta, abre tu juego con permisos de mantenimiento.

- **Para probar el ejemplo**, pulsa **Preparar prueba de Unity**.
- **Para usar tu juego**, elige una pregunta en **¿Qué quieres averiguar?**. Por ejemplo, para medir el tiempo de una sala, conserva `section_enter` y `section_exit`. Ponle un nombre a la build, guarda y crea la ronda de prueba. Puedes dejar el identificador de exportación en blanco.

Revisa la etiqueta de datos y pulsa **Abrir ronda y habilitar envíos**. Mantén esta primera ronda para pruebas internas.

## 2. Conecta tu juego una vez

En Unity 6 instala [el paquete](../packages/unity/README.md) desde `packages/unity/package.json`. Abre la escena inicial.

1. En el panel, pulsa **Conectar el editor de Unity → Generar token temporal**. Copia la dirección del servidor, el ID del proyecto y el token en **Tools → Playtest Lab**. Pulsa **Connect**. El token dura 15 minutos y es privado.
2. Elige la ronda de prueba y pulsa **Import into scene**. Si ya descargaste el JSON final, usa **Import final JSON instead** sin token.
3. En la pantalla de inicio, pulsa **Add consent screen**. Selecciona un objeto y un punto de control, pulsa **Add checkpoint to selection** y conecta `Reach()` al evento de tu juego. Repite para cada punto. Conecta `Playtest Actions → CompleteRun()` al final. Guarda la escena.
4. Prueba ambas opciones. Si rechazas compartir, el juego debe seguir funcionando. Si aceptas, llega al final, espera a que no queden envíos pendientes y busca los puntos de control y el cierre en **Revisar esta ronda**.

**Send synthetic test** sirve para comprobar el servidor. Genera una partida simulada sin ejecutar tu escena. Comprueba también el juego antes de enviarlo.

Para [Unity WebGL](../packages/unity/README.md#webgl), configura el origen HTTPS exacto de la página del juego y pide al operador que lo autorice. Para [Godot 4 de escritorio](../packages/godot/README.md), guarda el JSON final como `packages/godot/playtest.json`, abre el proyecto de ejemplo y pulsa F5. WebGL y Godot pierden los envíos pendientes al cerrar. Guarda el ID de borrado antes de salir.

## 3. Prepara la versión para jugadores

Pulsa **Crear una ronda con personas**. Define la duración y, si aparece, el cupo. Cada identificador distinto que comparte datos ocupa una plaza. Una misma persona puede usar varios identificadores.

En un proyecto Cloud revisa la etiqueta pública, el contacto de borrado y las opciones para dejar de compartir. Confirma y abre la ronda. En una instalación administrada, pide al operador que la abra.

**Importa la configuración final de la ronda con personas, guarda la escena y vuelve a compilar.** Si envías la versión de prueba, los datos llegarán a la ronda anterior. Usa un texto de consentimiento que tus jugadores entiendan. Los controles de ejemplo del juego están en inglés.

## 4. Comparte solo la invitación

1. Pulsa **Administrar invitación**. Escribe una tarea breve, una duración y los controles. Por ejemplo, «Llega al faro. Muévete con las flechas. Reserva 10 minutos».
2. Pega la URL HTTPS donde se juega o descarga la versión, por ejemplo una página de itch.io. Si el operador habilitó los ZIP privados, también puedes subir uno y elegirlo como destino. La portada PNG es opcional.
3. Pulsa **Crear enlace de invitación**. Ábrelo en una ventana privada, comprueba el destino y pulsa **Copiar enlace de invitación**. Comparte únicamente ese enlace. Enviar la encuesta durante la revisión cuenta como una respuesta.

Cualquiera que reciba el enlace puede reenviarlo. **Revocar enlace** lo invalida y conserva los totales. **Pausar envíos** también detiene la recepción de datos del juego. Ninguna de estas acciones borra copias ya descargadas ni una página externa.

## 5. Decide qué cambiar

En **Revisar esta ronda** mira primero cuántas partidas tienen un cierre y cuántas tienen huecos. Luego revisa los puntos de control y los resultados de la encuesta. Si ocho partidas llegaron a la sala y solo cuatro registraron la salida, averigua qué pasó antes de cambiar la dificultad. Un registro incompleto también puede explicar la diferencia.

La encuesta guarda totales por opción sin asociarlos a partidas. Los filtros de telemetría no cambian esos totales. Para evaluar una mejora, crea otra build y otra ronda con la misma tarea. En **Comparar builds** elige la ronda anterior. Solo aparecen rondas del mismo tipo y proyecto.

[Configuración del servidor Cloud](cloud.md) · [Límites de invitaciones y archivos](invitations.md)
