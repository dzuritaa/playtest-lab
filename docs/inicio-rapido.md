# Tu primera partida en Playtest Lab

Vas a comprobar que Unity envía una partida y que puedes verla en el panel. Necesitas **Docker con Compose v2**, **Unity 6** y la carpeta del proyecto. Usa la misma computadora para todo y datos ficticios.

## 1. Enciende el panel

Abre una terminal en la carpeta donde está `docker-compose.local.yml`. Con Docker en marcha, pega este comando y deja la terminal abierta.

```sh
docker compose -f docker-compose.local.yml up --build
```

Cuando aparezca **Login / Acceso**, abre [el panel local](http://127.0.0.1:8000/playtests/). El usuario es **local**. Copia la contraseña que aparece después de `local /`. Es privada y queda en los registros locales de Docker.

## 2. Prepara la prueba

1. Selecciona **Crear un juego**, escribe un título de ejemplo y pulsa **Preparar prueba de Unity**. La primera vez puedes dejar el estudio en blanco. Si ya existe uno, selecciónalo o escribe uno nuevo.
2. Revisa la etiqueta de datos. La ronda de prueba dura siete días, empieza pausada y tiene los comentarios desactivados.
3. Pulsa **Abrir ronda y habilitar envíos** y luego **Descargar configuración del cliente**. Guarda el archivo que empieza por `playtest-final-`. Deja el panel abierto.

Si tu equipo ya te asignó un juego vacío, entra al juego y elige **Configurar una nueva build** → **Preparar prueba de Unity**.

## 3. Juega el ejemplo

1. En Unity 6 abre un proyecto de escritorio. En **Window → Package Manager**, pulsa **+ → Install package from disk** y selecciona `packages/unity/package.json` de esta copia de Playtest Lab.
2. En el paquete **Playtest Lab**, abre **Samples** e importa **Tutorial playtest**. Busca `TutorialPlaytest` en la ventana Project y abre la escena.
3. Pulsa **Play → Choose Playtest Lab JSON** y elige el archivo que descargaste. Solo se usa durante esta sesión de Play.
4. Para enviar la prueba, elige **Share this playtest** y pulsa **Complete this step** tres veces. Espera a que **Pending observations** llegue a cero. Si eliges **Play without sharing**, puedes jugar sin enviar datos y se borra el historial local de esa ronda.

## 4. Comprueba el resultado

Vuelve al panel y pulsa **Revisar esta ronda**. Busca una partida completa con los tres puntos de control `intro`, `movement` y `finish`. Si solo llegó el inicio, actualiza el reporte después de terminar. La primera recepción confirma la conexión. El final confirma que se registró el cierre de la partida.

Para apagar el panel, pulsa **Ctrl+C** en la terminal. El mismo comando del paso 1 vuelve a abrirlo con tus datos. Si cambiaste la contraseña, usa la nueva.

## Usa tu propia escena

En **Tools → Playtest Lab**, elige **Import final JSON instead** y selecciona el archivo. Usa **Add consent screen** en tu escena de inicio. Para cada punto, selecciona un objeto y pulsa **Add checkpoint to selection**. Conecta su función `Reach()` al evento correspondiente. Al final llama a `Playtest Actions → CompleteRun()` y guarda la escena. [Guía del editor](../packages/unity/README.md#set-up-your-own-scene).

## Si ya tienes tus propios botones

Para probar tu escena puedes reutilizar la ronda de ejemplo. Si quieres otros puntos de control, crea una nueva build con esos nombres y su propia ronda. Usa el JSON final de esa ronda.

1. Arrastra el JSON a **Assets**. En un GameObject activo de la escena, selecciona **Add Component → Playtest Actions**. Unity añade **Playtest Client**. Suelta el JSON en **Configuration**.
2. Explica qué se comparte antes de pedir permiso. En **On Click ()** de cada botón pulsa **+**, arrastra el GameObject y elige una función de **Playtest Actions**. También puedes usar eventos de Unity que tu juego ya emita.
3. Conecta **Message** a un texto privado que acepte un valor dinámico de tipo `string`. Ahí aparecerán los errores, la ruta del archivo exportado o el identificador que el jugador solicite. Evita enviar ese texto a registros o servicios externos.

| Cuando el jugador… | Función |
|---|---|
| Acepta compartir e inicia la partida | `ShareAndStart()` |
| Llega a un punto de control | `Checkpoint(string)` con el nombre exacto, por ejemplo `intro` |
| Completa la partida | `CompleteRun()` |
| Vuelve a jugar con el permiso activo | `StartNextRun()` |
| Pide guardar su registro o consultar su ID de borrado | `ExportRecord()` o `ShowDeletionId()` |
| Quiere ocultar el mensaje | `HideMessage()` |
| Rechaza compartir o decide dejar de hacerlo | `StopSharingAndClear()` |

Mantén disponible la opción de jugar sin compartir. Antes de borrar, permite guardar el registro o consultar el ID. Dejar de compartir borra los datos locales de la ronda. Los envíos anteriores se gestionan con el operador. Si tu juego cambia de escena o usa eventos personalizados, consulta la [API de Unity](../packages/unity/README.md#instrument-your-own-game).

## Si te atoras

- **El puerto 8000 está ocupado.** Si abriste la demo de solo lectura, detenla con Ctrl+C antes de iniciar el panel editable.
- **No ves el selector de JSON.** Instala el paquete desde esta carpeta e importa la muestra actual. También puedes arrastrar el JSON a Assets y asignarlo en **Tutorial playtest → Playtest Client → Configuration** antes de pulsar Play.
- **No llega la partida.** Comprueba que la ronda esté abierta y que el JSON sea el de esa ronda. Si Unity bloquea HTTP local, usa **Player Settings → Allow downloads over HTTP → Allowed in Development Builds Only** para esta prueba.
- **Vas a invitar a otras personas.** La dirección local solo funciona en tu computadora. Sigue la [guía para invitar jugadores](playtests-externos.md) con un servidor HTTPS y una ronda aparte para personas.
