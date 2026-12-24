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
        private string message, deletionId, deletionLabel;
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
                GUILayout.Label("Playing without sharing clears this round's local records. Save your export or deletion ID first.", wrapped);
                if (GUILayout.Button("Share this playtest")) Share();
                if (GUILayout.Button("Play without sharing")) { ClearRecords(); StartTutorial(); }
            }
            else if (!finished)
            {
                GUILayout.Label(step == 0 ? "Step 1: read the introduction." : step == 1 ? "Step 2: try the movement checkpoint." : "Step 3: finish the tutorial.");
                if (GUILayout.Button("Complete this step"))
                {
                    if (client.HasConsent) client.Checkpoint(step == 0 ? "intro" : step == 1 ? "movement" : "finish");
                    step++;
                    if (step == 3)
                    {
                        finished = true;
                        if (client.HasConsent) client.FinishRun();
                    }
                }
            }
            else
            {
                GUILayout.Label("Tutorial complete.");
                if (GUILayout.Button("Play again")) StartTutorial();
            }
            if (decided && !client.HasConsent && GUILayout.Button("Share the next playthrough")) Share();
            GUILayout.Label(client.HasConsent ? "Sharing enabled. Pending observations: " + client.PendingEvents : "Sharing off.");
            LocalControls();
            if (!string.IsNullOrEmpty(client.LastError)) GUILayout.Label(client.LastError, wrapped);
            if (!string.IsNullOrEmpty(message)) GUILayout.Label(message, wrapped);
            GUILayout.EndScrollView();
            GUILayout.EndArea();
        }

        private void LocalControls()
        {
            GUILayout.Label("Export up to seven days of history or view your deletion ID without sharing. Clearing removes this round's queue, history and ID from this device. Saved exports and earlier uploads remain.", wrapped);
            if (GUILayout.Button("Export my local record"))
            {
                string path = Path.Combine(Application.persistentDataPath, "playtest-export-" + Guid.NewGuid().ToString("N") + ".json");
                message = client.ExportLocal(path) ? "Export saved to " + path : null;
            }
            if (deletionLabel != client.LabelUrl) deletionId = null;
            if (deletionId == null || !showId)
            {
                if (GUILayout.Button("Show my deletion ID"))
                {
                    deletionId = deletionId ?? client.GetDeletionId();
                    deletionLabel = client.LabelUrl;
                    showId = deletionId != null;
                    message = null;
                }
            }
            else
            {
                GUILayout.Label("To delete earlier uploads, send only this tester_id privately to the operator on the data label. Save it before closing. No request has been sent.", wrapped);
                GUILayout.TextField(deletionId);
                GUILayout.TextArea(deletionLabel);
                if (GUILayout.Button("Dismiss and forget ID")) deletionId = null;
            }
            if (decided && GUILayout.Button(client.HasConsent ? "Stop sharing and clear local records" : "Clear local records"))
                ClearRecords();
        }

        private void ClearRecords()
        {
            if (client.HasConsent)
            {
                deletionId = client.GetDeletionId();
                deletionLabel = client.LabelUrl;
                showId = false;
            }
            message = client.SetConsent(false) ? "Local records cleared." : null;
        }

        private void Share()
        {
            message = null;
            if (!client.SetConsent(true)) return;
            deletionId = null;
            StartTutorial();
        }

        private void StartTutorial()
        {
            decided = true;
            step = 0;
            finished = false;
            if (client.HasConsent) client.BeginRun();
        }
    }
}
