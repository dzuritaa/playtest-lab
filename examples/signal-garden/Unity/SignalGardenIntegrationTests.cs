using System;
using System.Collections;
using System.IO;
using NUnit.Framework;
using PlaytestLab;
using UnityEngine;
using UnityEngine.TestTools;

// This fixture is imported only into the independent integration host project.
public sealed class SignalGardenIntegrationTests
{
    [UnityTest]
    public IEnumerator SyntheticRelayObservationsReachTheConfiguredServer()
    {
        string configurationPath = Environment.GetEnvironmentVariable("PLAYTEST_LAB_INDEPENDENT_CONFIG");
        string exportPath = Environment.GetEnvironmentVariable("PLAYTEST_LAB_INDEPENDENT_EXPORT");
        Assert.That(File.Exists(configurationPath), Is.True, "Export a synthetic round configuration with the CLI first.");
        Assert.That(string.IsNullOrEmpty(exportPath), Is.False, "Set a new local export path.");
        var configuration = JsonUtility.FromJson<TelemetryConfiguration>(File.ReadAllText(configurationPath));
        Assert.That(configuration.is_test, Is.True, "Synthetic checks must never run in a human round.");
        var game = new GameObject("Independent relay integration");
        var client = game.AddComponent<PlaytestClient>();
        try
        {
            Assert.That(client.Configure(File.ReadAllText(configurationPath)), Is.True, client.LastError);
            Assert.That(client.SetConsent(true), Is.True, client.LastError);
            Assert.That(client.BeginRun(), Is.True, client.LastError);
            Assert.That(client.Checkpoint("workshop_entered"), Is.True, client.LastError);
            Assert.That(client.Track("relay_attempt", TelemetryProperty.Boolean("solved", true),
                TelemetryProperty.Integer("rotations", 3), TelemetryProperty.Option("tool", "prism")), Is.True, client.LastError);
            Assert.That(client.Checkpoint("relay_repaired"), Is.True, client.LastError);
            Assert.That(client.Checkpoint("garden_powered"), Is.True, client.LastError);
            Assert.That(client.FinishRun(), Is.True, client.LastError);
            double deadline = Time.realtimeSinceStartupAsDouble + 20;
            while (client.PendingEvents > 0 && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
            Assert.That(client.PendingEvents, Is.Zero, client.LastError);
            Assert.That(client.ExportLocal(exportPath), Is.True, client.LastError);
        }
        finally
        {
            client.SetConsent(false);
            UnityEngine.Object.DestroyImmediate(game);
        }
    }
}
