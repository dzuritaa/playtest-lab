using System;
using System.Collections.Generic;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace PlaytestLab.Editor
{
    /// <summary>Warns during builds if a bundled Playtest Lab configuration is a test, draft, or closed round.</summary>
    internal sealed class PlaytestBuildValidator : IPreprocessBuildWithReport
    {
        public int callbackOrder => 0;

        public void OnPreprocessBuild(BuildReport report)
        {
            var checkedPaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            foreach (var client in Resources.FindObjectsOfTypeAll<PlaytestClient>())
            {
                if (client == null || client.configuration == null || EditorUtility.IsPersistent(client)) continue;
                string assetPath = AssetDatabase.GetAssetPath(client.configuration);
                if (!string.IsNullOrEmpty(assetPath)) checkedPaths.Add(assetPath);
                ValidateText(client.configuration.text, string.IsNullOrEmpty(assetPath) ? client.name : assetPath);
            }

            var candidatePaths = new List<string>();
            if (AssetDatabase.IsValidFolder("Assets/PlaytestLab"))
            {
                foreach (string guid in AssetDatabase.FindAssets("t:TextAsset", new[] { "Assets/PlaytestLab" }))
                    candidatePaths.Add(AssetDatabase.GUIDToAssetPath(guid));
            }
            foreach (string rootCandidate in new[] { "Assets/playtest.json", "Assets/StreamingAssets/playtest.json" })
            {
                if (AssetDatabase.LoadAssetAtPath<TextAsset>(rootCandidate) != null)
                    candidatePaths.Add(rootCandidate);
            }

            foreach (string path in candidatePaths)
            {
                if (string.IsNullOrEmpty(path) || !path.EndsWith(".json", StringComparison.OrdinalIgnoreCase) || !checkedPaths.Add(path))
                    continue;
                var asset = AssetDatabase.LoadAssetAtPath<TextAsset>(path);
                if (asset != null) ValidateText(asset.text, path);
            }
        }

        internal static void ValidateText(string json, string source)
        {
            if (string.IsNullOrWhiteSpace(json)) return;
            TelemetryConfiguration config;
            try { config = TelemetryProtocol.ParseConfiguration(json); }
            catch (ArgumentException) { return; }

            if (config.is_test)
                Debug.LogWarning("[Playtest Lab] Bundled configuration '" + source + "' targets a synthetic test round (" + config.round_id + "). Replace it with a human round before shipping to players.");

            if (config.label_status == "draft")
                Debug.LogWarning("[Playtest Lab] Bundled configuration '" + source + "' uses a DRAFT data label. Export the FINAL configuration after opening the round.");

            if (DateTimeOffset.UtcNow >= TelemetryProtocol.Closing(config))
                Debug.LogWarning("[Playtest Lab] Bundled configuration '" + source + "' has already closed (" + config.closes_at + "). Players will not be able to submit telemetry.");
        }
    }
}
