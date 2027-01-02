using System;
using System.IO;
using System.Runtime.CompilerServices;
using UnityEditor;
using UnityEngine;
using UnityEngine.SceneManagement;

[assembly: InternalsVisibleTo("PlaytestLab.Editor.Tests")]

namespace PlaytestLab.Editor
{
    internal static class PlaytestSetup
    {
        internal static TelemetryConfiguration FinalConfiguration(string json)
        {
            var config = TelemetryProtocol.ParseConfiguration(json);
            if (config.label_status != "final" || string.IsNullOrEmpty(config.label_sha256))
                throw new ArgumentException("Open the round and download its final JSON.");
            return config;
        }

        internal static PlaytestClient ClientInScene()
        {
            PlaytestClient found = null;
            foreach (var root in SceneManager.GetActiveScene().GetRootGameObjects())
            foreach (var client in root.GetComponentsInChildren<PlaytestClient>(true))
            {
                if (found != null) throw new InvalidOperationException("Keep only one Playtest Client in this scene.");
                found = client;
            }
            return found;
        }

        internal static PlaytestClient Install(TelemetryConfiguration config)
        {
            var client = ClientInScene();
            // Re-encode only public protocol fields. Never copy a response, credential or arbitrary JSON into Assets.
            string json = TelemetryProtocol.ConfigurationJson(config);
            if (System.Text.RegularExpressions.Regex.IsMatch(json, "ptl_[A-Za-z0-9_-]{43}")) throw new ArgumentException("Remove credentials from this configuration.");
            const string folder = "Assets/PlaytestLab";
            if (!AssetDatabase.IsValidFolder(folder)) AssetDatabase.CreateFolder("Assets", "PlaytestLab");
            string path = folder + "/" + config.round_id + ".json";
            var asset = AssetDatabase.LoadAssetAtPath<TextAsset>(path);
            if (asset == null || asset.text != json)
            {
                path = AssetDatabase.GenerateUniqueAssetPath(path);
                using (var file = new StreamWriter(new FileStream(path, FileMode.CreateNew, FileAccess.Write))) file.Write(json);
                AssetDatabase.ImportAsset(path, ImportAssetOptions.ForceSynchronousImport);
                asset = AssetDatabase.LoadAssetAtPath<TextAsset>(path);
                if (asset == null) throw new IOException();
            }
            if (client == null)
            {
                var game = new GameObject("Playtest Lab");
                Undo.RegisterCreatedObjectUndo(game, "Add Playtest Lab");
                client = Undo.AddComponent<PlaytestClient>(game);
            }
            Undo.RecordObject(client, "Assign playtest configuration");
            client.configuration = asset;
            PrefabUtility.RecordPrefabInstancePropertyModifications(client);
            if (!client.TryGetComponent<PlaytestActions>(out _)) Undo.AddComponent<PlaytestActions>(client.gameObject);
            return client;
        }

        internal static void AddCheckpoint(PlaytestClient client, GameObject target, string name)
        {
            if (target == null || target.scene != client.gameObject.scene || target.TryGetComponent<PlaytestCheckpoint>(out _))
                throw new InvalidOperationException("Select a scene object without a Playtest Checkpoint.");
            var point = Undo.AddComponent<PlaytestCheckpoint>(target);
            point.client = client;
            point.checkpoint = name;
            PrefabUtility.RecordPrefabInstancePropertyModifications(point);
        }

        internal static void AddFinish(PlaytestClient client, GameObject target, PlaytestOutcome outcome)
        {
            if (target == null || target.scene != client.gameObject.scene || target.TryGetComponent<PlaytestFinish>(out _))
                throw new InvalidOperationException("Select a scene object without a Playtest Finish.");
            var finish = Undo.AddComponent<PlaytestFinish>(target);
            finish.client = client;
            finish.outcome = outcome;
            PrefabUtility.RecordPrefabInstancePropertyModifications(finish);
        }
    }
}
