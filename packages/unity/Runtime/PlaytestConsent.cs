using UnityEngine;

namespace PlaytestLab
{
    /// <summary>Optional player controls for games without their own consent screen.</summary>
    [DisallowMultipleComponent, RequireComponent(typeof(PlaytestClient))]
    public sealed class PlaytestConsent : MonoBehaviour
    {
        private PlaytestClient client;
        private bool minimized;
        private string deletionId, message;
        private Vector2 scroll;
        private GUIStyle wrapped, heading;

        private void Awake() => client = GetComponent<PlaytestClient>();

        private void OnGUI()
        {
            if (minimized)
            {
                if (GUI.Button(new Rect(12, 12, 200, 36), client.HasConsent
                    ? "Sharing · " + client.PendingEvents + " pending" : "Playtest · sharing off"))
                    minimized = false;
                return;
            }

            wrapped ??= new GUIStyle(GUI.skin.label) { wordWrap = true, richText = false, fontSize = 14 };
            heading ??= new GUIStyle(wrapped) { fontSize = 18, fontStyle = FontStyle.Bold };
            var panel = new Rect(12, 12, Mathf.Min(480, Screen.width - 24), Mathf.Min(550, Screen.height - 24));
            var color = GUI.color;
            GUI.color = new Color(0.07f, 0.10f, 0.14f);
            GUI.DrawTexture(panel, Texture2D.whiteTexture);
            GUI.color = color;
            GUILayout.BeginArea(panel, GUI.skin.box);
            scroll = GUILayout.BeginScrollView(scroll);
            GUILayout.Label("Playtest Lab  ·  " + (client.HasConsent ? "Sharing enabled" : "Sharing off"), heading);
            GUILayout.Label("Sharing is optional. The game sends checkpoints, timing, declared actions and outcomes with random IDs. See the data label for details, retention and the deletion contact.", wrapped);
            if (client.LabelUrl != null)
            {
                if (!string.IsNullOrEmpty(client.LabelSha256))
                    GUILayout.Label("Label fingerprint  " + client.LabelSha256.Substring(0, 16));
                GUILayout.Label(client.LabelUrl, wrapped);
                if (GUILayout.Button("Open data label", GUILayout.Height(32))) Application.OpenURL(client.LabelUrl);
            }
            if (PlaytestClient.SessionOnly)
                GUILayout.Label("Leaving or reloading loses your deletion ID, history and pending uploads. Save your ID or export first.", wrapped);
            else
                GUILayout.Label("The local queue and history can resume next time you opt in. Export or save your deletion ID before clearing.", wrapped);
            GUILayout.Label("Declining or stopping clears this round's local record. Earlier uploads and your own downloads remain.", wrapped);

            if (!client.HasConsent)
            {
                if (client.LabelUrl != null && client.ConfigurationWarning == null
                    && GUILayout.Button("Share and start a run", GUILayout.Height(38)))
                {
                    message = null;
                    if (client.SetConsent(true) && client.BeginRun()) Minimize();
                }
                if (GUILayout.Button("Play without sharing", GUILayout.Height(38))) Clear();
            }
            else
            {
                if (GUILayout.Button("Back to game · " + client.PendingEvents + " pending", GUILayout.Height(38))) Minimize();
                if (GUILayout.Button("Stop sharing and clear", GUILayout.Height(38))) Clear();
            }

            if (GUILayout.Button("Export my local record", GUILayout.Height(32))) message = client.ExportRecord();
            if (deletionId == null)
            {
                if (GUILayout.Button("Show my deletion ID", GUILayout.Height(32))) deletionId = client.GetDeletionId();
            }
            else
            {
                GUILayout.Label("Send only this ID privately to the operator on the label. No request has been sent.", wrapped);
                GUILayout.TextField(deletionId);
                if (GUILayout.Button("Hide ID")) deletionId = null;
            }
            if (client.ConfigurationWarning != null) GUILayout.Label(client.ConfigurationWarning, wrapped);
            if (!string.IsNullOrEmpty(message)) GUILayout.Label(message, wrapped);
            if (!string.IsNullOrEmpty(client.LastError)) GUILayout.Label(client.LastError, wrapped);
            GUILayout.EndScrollView();
            GUILayout.EndArea();
        }

        private void Clear()
        {
            if (client.SetConsent(false)) Minimize();
            else message = "Sharing is off. Retry clearing when storage is available.";
        }

        private void Minimize()
        {
            deletionId = message = null;
            minimized = true;
            scroll = Vector2.zero;
        }
    }
}
