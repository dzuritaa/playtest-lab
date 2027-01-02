using System;
using NUnit.Framework;
using UnityEditor;
using UnityEngine;

namespace PlaytestLab.Editor.Tests
{
    public sealed class SetupTests
    {
        private static TelemetryConfiguration Example() => new TelemetryConfiguration
        {
            format_version = 1, adapter = "standard-1", server_url = "https://example.org",
            build_id = Guid.NewGuid().ToString(), round_id = Guid.NewGuid().ToString(),
            collection_id = Guid.NewGuid().ToString(), closes_at = "2030-01-01T00:00:00Z",
            is_test = true, label_status = "final", label_sha256 = new string('a', 64),
            definition = new TelemetryDefinition { version = 1, checkpoints = new[] { "intro" }, events = Array.Empty<EventDefinition>() }
        };

        [Test] public void ImportRequiresFinalLabel()
        {
            var config = Example();
            config.label_status = "draft";
            Assert.Throws<ArgumentException>(() => PlaytestSetup.FinalConfiguration(JsonUtility.ToJson(config)));
        }

        [Test] public void ReimportReusesClientAndStoresOnlyPublicFields()
        {
            Assume.That(PlaytestSetup.ClientInScene(), Is.Null, "Use an empty test scene.");
            GameObject target = null, created = null;
            var config = Example();
            string path = "Assets/PlaytestLab/" + config.round_id + ".json";
            bool createdFolder = !AssetDatabase.IsValidFolder("Assets/PlaytestLab");
            try
            {
                string json = JsonUtility.ToJson(config).Insert(1, "\"private\":\"do-not-store\",");
                var settings = PlaytestSetup.FinalConfiguration(json);
                var client = PlaytestSetup.Install(settings);
                created = client.gameObject;
                Assert.That(client.configuration.text, Does.Not.Contain("do-not-store"));
                Assert.That(AssetDatabase.GetAssetPath(client.configuration), Is.EqualTo(path));
                Assert.That(PlaytestSetup.Install(settings), Is.SameAs(client));
                Assert.That(client.GetComponent<PlaytestActions>(), Is.Not.Null);
                target = new GameObject("Gate");
                PlaytestSetup.AddCheckpoint(client, target, "intro");
                var point = target.GetComponent<PlaytestCheckpoint>();
                Assert.That(point.client, Is.SameAs(client));
                Assert.That(point.checkpoint, Is.EqualTo("intro"));
                Assert.Throws<InvalidOperationException>(() => PlaytestSetup.AddCheckpoint(client, target, "intro"));
                PlaytestSetup.AddFinish(client, target, PlaytestOutcome.Failed);
                var finish = target.GetComponent<PlaytestFinish>();
                Assert.That(finish.client, Is.SameAs(client));
                Assert.That(finish.outcome, Is.EqualTo(PlaytestOutcome.Failed));
                Assert.Throws<InvalidOperationException>(() => PlaytestSetup.AddFinish(client, target, PlaytestOutcome.Completed));
            }
            finally
            {
                if (target != null) UnityEngine.Object.DestroyImmediate(target);
                if (created != null) UnityEngine.Object.DestroyImmediate(created);
                AssetDatabase.DeleteAsset(path);
                if (createdFolder && System.IO.Directory.Exists("Assets/PlaytestLab")
                    && System.IO.Directory.GetFileSystemEntries("Assets/PlaytestLab").Length == 0)
                    AssetDatabase.DeleteAsset("Assets/PlaytestLab");
            }
        }
    }
}
