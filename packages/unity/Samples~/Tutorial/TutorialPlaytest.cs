using System;
using System.IO;
using UnityEngine;

namespace PlaytestLab.Samples
{
    /// <summary>Add this and PlaytestClient to a GameObject in an empty scene.</summary>
    [RequireComponent(typeof(PlaytestClient))]
    public sealed class TutorialPlaytest : MonoBehaviour
    {
        public PlaytestClient client;
        private int step;
        private bool decided, finished;
        private string message;
        private GUIStyle wrapped;
        private void Awake() { if (client == null) client = GetComponent<PlaytestClient>(); }
        private void OnGUI()
        {
            if (wrapped == null) wrapped = new GUIStyle(GUI.skin.label) { wordWrap = true };
            GUILayout.BeginArea(new Rect(24, 24, Mathf.Min(600, Screen.width - 48), Screen.height - 48), GUI.skin.box);
            GUILayout.Label("Tutorial playtest");
            if (!decided)
            {
                GUILayout.Label("Optional telemetry: this example records tutorial checkpoints and an explicit ending, with random IDs for this round. No player name, account, email or device ID is requested. You can play without sharing, stop collection and clear local records, or export your record.", wrapped);
                if (!string.IsNullOrEmpty(client.LabelSha256))
                {
                    string hash = client.LabelSha256;
                    GUILayout.Label("Data label " + hash.Substring(0, 4) + " " + hash.Substring(4, 4) + " " + hash.Substring(8, 4) + " " + hash.Substring(12, 4) + " · " + client.LabelUrl, wrapped);
                }
                if (GUILayout.Button("Share this playtest")) { decided = true; client.SetConsent(true); StartTutorial(); }
                if (GUILayout.Button("Play without sharing")) { decided = true; client.SetConsent(false); StartTutorial(); }
            }
            else if (!finished)
            {
                GUILayout.Label(step == 0 ? "Step 1: read the introduction." : step == 1 ? "Step 2: try the movement checkpoint." : "Step 3: finish the tutorial.");
                if (GUILayout.Button("Complete this step"))
                {
                    client.Checkpoint(step == 0 ? "intro" : step == 1 ? "movement" : "finish");
                    step++;
                    if (step == 3) { finished = true; client.FinishRun(); }
                }
            }
            else
            {
                GUILayout.Label("Tutorial complete. You can review the received checkpoints in Playtest Lab.");
                if (GUILayout.Button("Play again")) StartTutorial();
            }
            if (client.HasConsent)
            {
                if (GUILayout.Button("Stop sharing and clear local records")) client.SetConsent(false);
                if (GUILayout.Button("Export my local record"))
                {
                    string path = Path.Combine(Application.persistentDataPath, "playtest-export-" + Guid.NewGuid().ToString("N") + ".json");
                    if (client.ExportLocal(path)) message = "Export saved to " + path;
                }
            }
            else if (decided && GUILayout.Button("Share the next playthrough"))
            {
                if (client.SetConsent(true)) StartTutorial();
            }
            GUILayout.Label("Pending observations: " + client.PendingEvents);
            if (!string.IsNullOrEmpty(client.LastError)) GUILayout.Label(client.LastError, wrapped);
            if (!string.IsNullOrEmpty(message)) GUILayout.Label(message, wrapped);
            GUILayout.EndArea();
        }
        private void StartTutorial() { step = 0; finished = false; client.BeginRun(); }
    }
}
