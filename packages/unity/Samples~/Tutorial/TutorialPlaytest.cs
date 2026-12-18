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
        private bool decided, finished, showId;
        private string message, deletionId;
        private Vector2 scroll;
        private GUIStyle wrapped;
        private void Awake() { if (client == null) client = GetComponent<PlaytestClient>(); }
        private void OnGUI()
        {
            if (wrapped == null) wrapped = new GUIStyle(GUI.skin.label) { wordWrap = true };
            GUILayout.BeginArea(new Rect(24, 24, Mathf.Min(600, Screen.width - 48), Screen.height - 48), GUI.skin.box);
            scroll = GUILayout.BeginScrollView(scroll);
            GUILayout.Label("Tutorial playtest");
            if (client.ConfigurationWarning != null) GUILayout.Label(client.ConfigurationWarning, wrapped);
            if (!decided)
            {
                GUILayout.Label("Optional telemetry: this example records tutorial checkpoints and an explicit ending, with random IDs for this round. No player name, account, email or device ID is requested. You can play without sharing, stop collection and clear local records, or export your record.", wrapped);
                if (!string.IsNullOrEmpty(client.LabelSha256))
                {
                    string hash = client.LabelSha256;
                    GUILayout.Label("Data label " + hash.Substring(0, 4) + " " + hash.Substring(4, 4) + " " + hash.Substring(8, 4) + " " + hash.Substring(12, 4) + " · " + client.LabelUrl, wrapped);
                }
                GUILayout.Label("Playing without sharing clears this round's local history. If you shared earlier, save your deletion ID first.", wrapped);
                if (GUILayout.Button("Show my previous deletion ID"))
                {
                    deletionId = client.GetDeletionId();
                    showId = deletionId != null;
                    message = deletionId == null ? "No previous ID available. Check a saved export for tester_id." : null;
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
                if (GUILayout.Button("Stop sharing and clear local records"))
                {
                    deletionId = client.GetDeletionId();
                    showId = false;
                    client.SetConsent(false);
                    message = "Sharing stopped. You can still ask the operator to delete earlier uploads.";
                }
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
            if (!string.IsNullOrEmpty(deletionId))
            {
                if (!showId && GUILayout.Button("Show deletion ID for earlier uploads")) showId = true;
                if (showId)
                {
                    GUILayout.Label("Send this tester_id privately to the operator on the data label. Save it before closing. No request has been sent.", wrapped);
                    GUILayout.TextField(deletionId);
                    GUILayout.TextField(client.LabelUrl);
                }
                if (GUILayout.Button("Dismiss and forget ID")) deletionId = null;
            }
            GUILayout.Label("Pending observations: " + client.PendingEvents);
            if (!string.IsNullOrEmpty(client.LastError)) GUILayout.Label(client.LastError, wrapped);
            if (!string.IsNullOrEmpty(message)) GUILayout.Label(message, wrapped);
            GUILayout.EndScrollView();
            GUILayout.EndArea();
        }
        private void StartTutorial() { step = 0; finished = false; client.BeginRun(); }
    }
}
