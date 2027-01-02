using UnityEngine;
using UnityEngine.Events;

namespace PlaytestLab
{
    public enum PlaytestLanguage { Auto, English, Spanish }

    /// <summary>Optional player controls for games without their own consent screen.</summary>
    [DisallowMultipleComponent, RequireComponent(typeof(PlaytestClient))]
    public sealed class PlaytestConsent : MonoBehaviour
    {
        [SerializeField] private PlaytestLanguage language = PlaytestLanguage.Auto;
        [SerializeField, TextArea(2, 4)] private string observationNote = "";
        [SerializeField] private UnityEvent onPlayRequested = new UnityEvent();

        private PlaytestClient client;
        private bool minimized;
        private bool spanish;
        private string deletionId, message;
        private Vector2 scroll;
        private GUIStyle wrapped, heading;

        private bool cachedHasConsent, cachedHasActiveRun;
        private int cachedPending = -1;
        private string cachedBadgeLabel, cachedBackLabel;

        private void Awake()
        {
            client = GetComponent<PlaytestClient>();
            spanish = language == PlaytestLanguage.Spanish
                || (language == PlaytestLanguage.Auto && Application.systemLanguage == SystemLanguage.Spanish);
        }

        private string Copy(string english, string es) => spanish ? es : english;

        private void RefreshCachedLabels()
        {
            bool consent = client.HasConsent;
            bool active = client.HasActiveRun;
            int pending = client.PendingEvents;
            if (cachedBadgeLabel != null && consent == cachedHasConsent && active == cachedHasActiveRun && pending == cachedPending)
                return;
            cachedHasConsent = consent;
            cachedHasActiveRun = active;
            cachedPending = pending;
            if (!consent)
            {
                cachedBadgeLabel = Copy("Playtest · sharing off", "Playtest · sin compartir");
                cachedBackLabel = Copy("Back to game", "Volver al juego");
                return;
            }
            string state = active ? Copy("Sharing", "Compartiendo") : Copy("Run ended", "Partida finalizada");
            string suffix = pending == 0
                ? Copy(" · Sent", " · Enviado")
                : (spanish
                    ? (pending == 1 ? " · 1 pendiente" : " · " + pending + " pendientes")
                    : " · " + pending + " pending");
            cachedBadgeLabel = state + suffix;
            cachedBackLabel = Copy("Back to game", "Volver al juego") + suffix;
        }

        private void OnGUI()
        {
            RefreshCachedLabels();
            HandleShortcuts();

            float scale = Screen.dpi > 0f ? Mathf.Clamp(Screen.dpi / 96f, 1f, 2.25f) : 1f;
            var previousMatrix = GUI.matrix;
            GUI.matrix = Matrix4x4.TRS(Vector3.zero, Quaternion.identity, new Vector3(scale, scale, 1f));
            float viewWidth = Screen.width / scale;
            float viewHeight = Screen.height / scale;

            try
            {
                if (minimized)
                {
                    if (GUI.Button(new Rect(12, 12, 230, 36), cachedBadgeLabel))
                        minimized = false;
                    return;
                }

                wrapped ??= new GUIStyle(GUI.skin.label) { wordWrap = true, richText = false, fontSize = 14 };
                heading ??= new GUIStyle(wrapped) { fontSize = 18, fontStyle = FontStyle.Bold };
                var panel = new Rect(12, 12, Mathf.Min(480, viewWidth - 24), Mathf.Min(580, viewHeight - 24));
                var color = GUI.color;
                GUI.color = new Color(0.07f, 0.10f, 0.14f);
                GUI.DrawTexture(panel, Texture2D.whiteTexture);
                GUI.color = color;
                GUILayout.BeginArea(panel, GUI.skin.box);
                scroll = GUILayout.BeginScrollView(scroll);
                GUILayout.Label(
                    "Playtest Lab  ·  " + (client.HasConsent
                        ? Copy("Sharing enabled", "Compartiendo")
                        : Copy("Sharing off", "Sin compartir")),
                    heading);
                GUILayout.Label(Copy(
                    "Sharing is optional. The game sends checkpoints, timing, declared actions and outcomes with random IDs. See the data label for details, retention and the deletion contact.",
                    "Compartir es opcional. El juego envía puntos de control, tiempos, acciones declaradas y resultados con identificadores aleatorios. Consulta la etiqueta de datos para detalles, retención y contacto de borrado."),
                    wrapped);
                if (!string.IsNullOrWhiteSpace(observationNote))
                    GUILayout.Label(observationNote.Trim(), wrapped);
                if (client.LabelUrl != null)
                {
                    if (!string.IsNullOrEmpty(client.LabelSha256))
                        GUILayout.Label(Copy("Label fingerprint  ", "Código de etiqueta  ") + client.LabelSha256.Substring(0, 16));
                    GUILayout.Label(client.LabelUrl, wrapped);
                    if (GUILayout.Button(Copy("Open data label", "Abrir etiqueta de datos"), GUILayout.Height(32)))
                        Application.OpenURL(client.LabelUrl);
                }
                if (PlaytestClient.SessionOnly)
                    GUILayout.Label(Copy(
                        "Leaving or reloading loses your deletion ID, history and pending uploads. Save your ID or export first.",
                        "Salir o recargar borra tu ID de borrado, historial y envíos pendientes. Guarda tu ID o exporta primero."),
                        wrapped);
                else
                    GUILayout.Label(Copy(
                        "The local queue and history can resume next time you opt in. Export or save your deletion ID before clearing.",
                        "La cola y el historial local pueden reanudarse al volver a aceptar. Exporta o guarda tu ID de borrado antes de borrar."),
                        wrapped);
                GUILayout.Label(Copy(
                    "Declining or stopping clears this round's local record. Earlier uploads and your own downloads remain.",
                    "Rechazar o detener borra el registro local de esta ronda. Los envíos anteriores y tus descargas se conservan."),
                    wrapped);

                if (!client.HasConsent)
                {
                    if (client.LabelUrl != null && client.ConfigurationWarning == null
                        && GUILayout.Button(Copy("Share & Play", "Compartir y jugar"), GUILayout.Height(38)))
                        ShareAndPlay();
                    if (GUILayout.Button(Copy("Play without sharing", "Jugar sin compartir"), GUILayout.Height(38)))
                        PlayWithoutSharing();
                }
                else
                {
                    if (!client.HasActiveRun
                        && GUILayout.Button(Copy("Share another run", "Compartir otra partida"), GUILayout.Height(38)))
                        StartNextRun();
                    if (GUILayout.Button(cachedBackLabel, GUILayout.Height(38)))
                        Minimize();
                    if (GUILayout.Button(Copy("Stop sharing and clear", "Dejar de compartir y borrar"), GUILayout.Height(38)))
                        Clear();
                }

                if (GUILayout.Button(Copy("Export my local record", "Exportar mi registro local"), GUILayout.Height(32)))
                    message = client.ExportRecord();
                if (deletionId == null)
                {
                    if (GUILayout.Button(Copy("Show my deletion ID", "Ver mi ID de borrado"), GUILayout.Height(32)))
                        deletionId = client.GetDeletionId();
                }
                else
                {
                    GUILayout.Label(Copy(
                        "Send only this ID privately to the operator on the label. No request has been sent.",
                        "Envía solo este ID en privado al operador en la etiqueta. No se ha enviado ninguna solicitud."),
                        wrapped);
                    GUILayout.BeginHorizontal();
                    GUILayout.TextField(deletionId);
                    if (GUILayout.Button(Copy("Copy ID", "Copiar ID"), GUILayout.Width(96)))
                    {
                        GUIUtility.systemCopyBuffer = deletionId;
                        message = Copy("Deletion ID copied.", "ID de borrado copiado.");
                    }
                    GUILayout.EndHorizontal();
                    if (GUILayout.Button(Copy("Hide ID", "Ocultar ID")))
                        deletionId = null;
                }
                if (client.ConfigurationWarning != null) GUILayout.Label(client.ConfigurationWarning, wrapped);
                if (!string.IsNullOrEmpty(message)) GUILayout.Label(message, wrapped);
                if (!string.IsNullOrEmpty(client.LastError)) GUILayout.Label(client.LastError, wrapped);
                GUILayout.EndScrollView();
                GUILayout.EndArea();
            }
            finally
            {
                GUI.matrix = previousMatrix;
            }
        }

        private void HandleShortcuts()
        {
            var current = Event.current;
            if (current == null || current.type != EventType.KeyDown) return;
            if (current.keyCode == KeyCode.Escape)
            {
                current.Use();
                if (minimized) minimized = false;
                else Minimize();
            }
            else if (!minimized && (current.keyCode == KeyCode.Return || current.keyCode == KeyCode.KeypadEnter)
                && GUIUtility.keyboardControl == 0)
            {
                current.Use();
                if (!client.HasConsent)
                {
                    if (client.LabelUrl != null && client.ConfigurationWarning == null) ShareAndPlay();
                    else PlayWithoutSharing();
                }
                else if (!client.HasActiveRun) StartNextRun();
                else Minimize();
            }
        }

        public void ShareAndPlay()
        {
            message = null;
            if (client.SetConsent(true) && client.BeginRun())
            {
                Minimize();
                onPlayRequested?.Invoke();
            }
        }

        public void PlayWithoutSharing()
        {
            Clear();
            onPlayRequested?.Invoke();
        }

        public void StartNextRun()
        {
            if (!client.HasConsent || client.HasActiveRun) return;
            message = null;
            if (client.BeginRun())
            {
                Minimize();
                onPlayRequested?.Invoke();
            }
        }

        private void Clear()
        {
            if (client.SetConsent(false)) Minimize();
            else message = Copy(
                "Sharing is off. Retry clearing when storage is available.",
                "Compartir está desactivado. Vuelve a intentar borrar cuando el almacenamiento esté disponible.");
        }

        private void Minimize()
        {
            deletionId = message = null;
            minimized = true;
            scroll = Vector2.zero;
        }
    }
}
