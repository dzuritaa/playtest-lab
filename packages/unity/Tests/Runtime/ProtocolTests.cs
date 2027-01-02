using System;
using System.Collections;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using NUnit.Framework;
using UnityEngine;
using UnityEngine.TestTools;

namespace PlaytestLab.Tests
{
    public sealed class ProtocolTests
    {
        private static TelemetryConfiguration Configuration()
        {
            return new TelemetryConfiguration { format_version = 1, server_url = "https://playtests.example.invalid", adapter = "standard-1",
                build_id = Guid.NewGuid().ToString("D"), round_id = Guid.NewGuid().ToString("D"), collection_id = Guid.NewGuid().ToString("D"),
                closes_at = "2030-01-01T00:00:00+00:00", is_test = true,
                definition = new TelemetryDefinition { version = 1, checkpoints = new[] { "intro", "movement", "finish" }, events = new[] {
                    new EventDefinition { name = "jump", fields = new[] { new PropertyDefinition { name = "height", type = "number", min = 0, max = 10 } } } } } };
        }

        [TestCase("https://user:secret@example.org")]
        [TestCase("http://example.org")]
        [TestCase("https://example.org/?token=secret")]
        [TestCase("https://example.org/#secret")]
        [TestCase("https://example.org/secret")]
        [TestCase("https://example.org/secret/..")]
        public void RejectsInsecureOrCredentialBearingOrigins(string origin)
        {
            var error = Assert.Throws<ArgumentException>(() => TelemetryProtocol.ServerOrigin(origin));
            Assert.That(error.Message, Does.Not.Contain("secret"));
        }

        [Test] public void CheckpointObjectRequiresAnActiveSharedRun()
        {
            var game = new GameObject("Playtest controls");
            var target = new GameObject("Gate");
            try
            {
                var panel = game.AddComponent<PlaytestConsent>();
                var client = panel.GetComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(Configuration())), Is.True);
                var point = target.AddComponent<PlaytestCheckpoint>();
                point.client = client;
                point.checkpoint = "intro";
                point.Reach();
                Assert.That(client.HasConsent, Is.False);
                Assert.That(client.PendingEvents, Is.Zero);
                Assert.That(client.SetConsent(true) && client.BeginRun(), Is.True);
                point.Reach();
                target.SetActive(false);
                point.onEnable = true;
                target.SetActive(true);
                Assert.That(client.PendingEvents, Is.EqualTo(3));
                Assert.That(client.SetConsent(false), Is.True);
                point.Reach();
                Assert.That(client.PendingEvents, Is.Zero);
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(target);
                UnityEngine.Object.DestroyImmediate(game);
            }
        }

        [Test] public void InspectorActionsRequireOptInAndStopAfterClearing()
        {
            var game = new GameObject("Playtest buttons");
            try
            {
                var actions = game.AddComponent<PlaytestActions>();
                var client = game.GetComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(Configuration())), Is.True);
                string feedback = null;
                actions.message.AddListener(value => feedback = value);
                actions.StartNextRun();
                actions.Checkpoint("intro");
                actions.CompleteRun();
                Assert.That(client.HasConsent, Is.False);
                Assert.That(client.PendingEvents, Is.Zero);
                actions.ShareAndStart();
                actions.Checkpoint("unknown");
                Assert.That(feedback, Does.Contain("not declared"));
                actions.Checkpoint("intro");
                actions.CompleteRun();
                Assert.That(client.PendingEvents, Is.EqualTo(3));
                actions.ShowDeletionId();
                Assert.That(feedback, Is.EqualTo(client.GetDeletionId()));
                actions.HideMessage();
                Assert.That(feedback, Is.Empty);
                actions.StopSharingAndClear();
                actions.StartNextRun();
                Assert.That(client.HasConsent, Is.False);
                Assert.That(client.GetDeletionId(), Is.Null);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); }
        }

        [Test] public void PropertiesRespectTheExactDefinitionAndBounds()
        {
            var config = Configuration();
            Assert.That(TelemetryProtocol.CustomData(config.definition, "jump", new[] { TelemetryProperty.Number("height", 2.5) }), Does.Contain("2.5"));
            Assert.Throws<ArgumentException>(() => TelemetryProtocol.CustomData(config.definition, "jump", new[] { TelemetryProperty.Number("height", double.NaN) }));
            var range = Assert.Throws<ArgumentException>(() => TelemetryProtocol.CustomData(config.definition, "jump", new[] { TelemetryProperty.Number("height", 20) }));
            Assert.That(range.Message, Does.Contain("height").And.Contain("jump").And.Not.Contain("20"));
            Assert.Throws<ArgumentException>(() => TelemetryProtocol.CustomData(config.definition, "jump", new[] { TelemetryProperty.Boolean("height", true) }));
            var missing = Assert.Throws<ArgumentException>(() => TelemetryProtocol.CustomData(config.definition, "unknown", new TelemetryProperty[0]));
            Assert.That(missing.Message, Does.Contain("unknown"));
            Assert.That(TelemetryProtocol.ParseErrorCode("{\"error\":\"tester_erased\"}"), Is.EqualTo("tester_erased"));
            Assert.That(TelemetryProtocol.ParseErrorCode("{\"error\":\"collection_closed\"}"), Is.EqualTo("collection_closed"));
            Assert.That(TelemetryProtocol.ParseErrorCode("not-json"), Is.Null);
            Assert.That(TelemetryProtocol.ParseErrorCode("{\"error\":\"tester_erased\"}junk"), Is.Null);
            Assert.That(TelemetryProtocol.DescribeUploadError(403, "origin_denied", false), Does.Contain("origin_denied"));
            Assert.That(TelemetryProtocol.DescribeUploadError(503, "collection_paused", true), Does.Contain("collection_paused"));
            Assert.That(TelemetryProtocol.DescribeUploadError(422, "schema_invalid", false), Does.Contain("schema_invalid"));
            Assert.That(TelemetryProtocol.DescribeUploadError(429, "rate_limited", true), Does.Contain("rate_limited"));
        }

        [Test] public void ConfigureTrackAndBeginRunReportSafeDiagnosticErrors()
        {
            var game = new GameObject("Playtest error test");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure("{\"format_version\":1,\"server_url\":\"https://user:secret@example.invalid\",\"adapter\":\"standard-1\",\"build_id\":\"" + Guid.NewGuid().ToString("D") + "\",\"round_id\":\"" + Guid.NewGuid().ToString("D") + "\",\"collection_id\":\"" + Guid.NewGuid().ToString("D") + "\",\"closes_at\":\"2030-01-01T00:00:00+00:00\",\"definition\":{\"version\":1,\"checkpoints\":[],\"events\":[]}}"), Is.False);
                Assert.That(client.LastError, Does.Contain("HTTPS").And.Not.Contain("secret"));
                var config = Configuration();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                Assert.That(client.BeginRun(), Is.False);
                Assert.That(client.LastError, Is.Not.Null.And.Not.Empty);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.True);
                Assert.That(client.Track("jump", TelemetryProperty.Number("height", 99)), Is.False);
                Assert.That(client.LastError, Does.Contain("height").And.Contain("jump").And.Not.Contain("99"));
                Assert.That(client.SetConsent(false), Is.True);
                config.closes_at = "2020-01-01T00:00:00+00:00";
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.False);
                Assert.That(client.LastError, Does.Contain("local clock"));
                Assert.That(client.SetConsent(false), Is.True);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); }
        }

        [Test] public void ExportedConfigurationRoundTripsWithoutAddingOptionalPropertyKeys()
        {
            var config = Configuration();
            config.definition.events[0].fields = new[] { new PropertyDefinition { name = "won", type = "boolean" },
                new PropertyDefinition { name = "level", type = "enum", choices = new[] { "one", "two" } } };
            config.server_url = "https://example.org:443/";
            string json = TelemetryProtocol.ConfigurationJson(config);
            Assert.That(TelemetryProtocol.ParseConfiguration(json).server_url, Is.EqualTo(config.server_url));
            Assert.That(json, Does.Not.Contain("\"min\""));
            Assert.That(TelemetryProtocol.ParseConfiguration(json).definition.events[0].fields[1].choices.Length, Is.EqualTo(2));
            config.server_url = "https://user:password@example.invalid";
            Assert.Throws<ArgumentException>(() => TelemetryProtocol.ParseConfiguration(TelemetryProtocol.ConfigurationJson(config)));
        }

        [TestCase(null)] [TestCase("")] [TestCase("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")]
        public void LabelHashRoundTripsAndIsExposedBeforeConsent(string hash)
        {
            var config = Configuration();
            config.label_sha256 = hash;
            string json = TelemetryProtocol.ConfigurationJson(config);
            Assert.That(json.Contains("label_sha256"), Is.EqualTo(!string.IsNullOrEmpty(hash)));
            Assert.That(TelemetryProtocol.ParseConfiguration(json).label_sha256, Is.EqualTo(string.IsNullOrEmpty(hash) ? null : hash));
            var game = new GameObject("Playtest label test");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(json), Is.True);
                Assert.That(client.LabelSha256, Is.EqualTo(string.IsNullOrEmpty(hash) ? null : hash));
                Assert.That(client.LabelUrl, Is.EqualTo(config.server_url + "/playtests/labels/" + config.round_id + "/"));
                Assert.That(client.HasConsent, Is.False);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); }
        }

        [TestCase("draft", false, true)]
        [TestCase("draft", true, false)]
        [TestCase("final", false, false)]
        [TestCase(null, false, false)]
        public void OnlyHumanDraftsWarnBeforeConsent(string status, bool synthetic, bool warn)
        {
            var config = Configuration();
            config.label_status = status;
            config.is_test = synthetic;
            string json = TelemetryProtocol.ConfigurationJson(config);
            Assert.That(TelemetryProtocol.ParseConfiguration(json).label_status, Is.EqualTo(status));
            var game = new GameObject("Playtest draft test");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                if (warn) LogAssert.Expect(LogType.Warning, new System.Text.RegularExpressions.Regex("DRAFT.*FINAL"));
                Assert.That(client.Configure(json), Is.True);
                Assert.That(client.ConfigurationWarning != null, Is.EqualTo(warn));
                Assert.That(client.HasConsent, Is.False);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); }
        }

        [TestCase("short")] [TestCase("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdeF")]
        [TestCase("0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n")]
        public void InvalidLabelHashIsRejected(string hash)
        {
            var config = Configuration(); config.label_sha256 = hash;
            Assert.Throws<ArgumentException>(() => TelemetryProtocol.ParseConfiguration(TelemetryProtocol.ConfigurationJson(config)));
        }

        [TestCase("unknown")] [TestCase("DRAFT")] [TestCase("final\n")]
        public void InvalidLabelStatusIsRejected(string status)
        {
            var config = Configuration(); config.label_status = status;
            Assert.Throws<ArgumentException>(() => TelemetryProtocol.ParseConfiguration(TelemetryProtocol.ConfigurationJson(config)));
        }

        [Test] public void ConsentAndClearingAreRequiredBeforeAnyObservation()
        {
            var game = new GameObject("Playtest Lab consent test");
            var client = game.AddComponent<PlaytestClient>();
            try
            {
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(Configuration())), Is.True);
                Assert.That(client.BeginRun(), Is.False);
                Assert.That(client.PendingEvents, Is.Zero);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.True);
                Assert.That(client.Checkpoint("undeclared"), Is.False);
                Assert.That(client.Checkpoint("intro"), Is.True);
                Assert.That(client.PendingEvents, Is.EqualTo(2));
                Assert.That(client.SetConsent(false), Is.True);
                Assert.That(client.PendingEvents, Is.Zero);
                Assert.That(client.HasConsent, Is.False);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); }
        }

        [Test] public void DeletionIdSurvivesRestartWithoutRenewingConsentAndClearsOnStop()
        {
            var config = Configuration();
            string json = TelemetryProtocol.ConfigurationJson(config);
            string export = Path.Combine(Application.temporaryCachePath, config.round_id + ".json");
            var game = new GameObject("Deletion request test");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(json), Is.True);
                Assert.That(client.GetDeletionId(), Is.Null);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.True);
                string id = client.GetDeletionId();
                Assert.That(TelemetryProtocol.IsId(id), Is.True);
                UnityEngine.Object.DestroyImmediate(game);
                game = new GameObject("Returning player");
                client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(json), Is.True);
                Assert.That(client.GetDeletionId(), Is.EqualTo(id));
                Assert.That(client.ExportLocal(export), Is.True, client.LastError);
                Assert.That(client.HasConsent, Is.False);
                Assert.That(client.PendingEvents, Is.Zero);
                Assert.That(client.SetConsent(false), Is.True);
                Assert.That(client.GetDeletionId(), Is.Null);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.GetDeletionId(), Is.Not.EqualTo(id));
                Assert.That(client.SetConsent(false), Is.True);
            }
            finally { UnityEngine.Object.DestroyImmediate(game); File.Delete(export); }
        }

        [Test] public void LocalAccessHonorsRetentionAndRecoversFromStorageErrorsWithoutConsent()
        {
            var config = Configuration();
            string storage = Path.Combine(Application.persistentDataPath, "playtest-lab-" + config.round_id + ".json");
            string export = Path.Combine(Application.temporaryCachePath, config.round_id + ".json");
            var game = new GameObject("Local access");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(client.GetDeletionId(), Is.Null);
                Assert.That(File.Exists(storage), Is.False);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.True);
                Assert.That(client.Checkpoint("intro"), Is.True);
                string id = client.GetDeletionId();
                UnityEngine.Object.DestroyImmediate(game);
                game = new GameObject("Local access after restart");
                client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                var record = JsonUtility.FromJson<Journal>(File.ReadAllText(storage));
                record.history_omitted = 3;
                record.history[0].created_unix = DateTimeOffset.UtcNow.AddDays(-8).ToUnixTimeSeconds();
                File.WriteAllText(storage, JsonUtility.ToJson(record));
                using (new FileStream(storage + ".lock", FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                {
                    Assert.That(client.GetDeletionId(), Is.Null);
                    Assert.That(client.ExportLocal(export), Is.False);
                    Assert.That(client.LastError, Does.Contain("read"));
                    Assert.That(client.SetConsent(false), Is.False);
                }
                Assert.That(client.ExportLocal(export), Is.True, client.LastError);
                string saved = File.ReadAllText(export);
                Assert.That(saved, Does.Contain("\"history_omitted\":4").And.Contain("checkpoint").And.Not.Contain("run_started"));
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(File.ReadAllText(export), Is.EqualTo(saved));
                File.Delete(export);
                record.history[1].created_unix = record.history[0].created_unix;
                File.WriteAllText(storage, JsonUtility.ToJson(record));
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(client.LastError, Does.Contain("expired"));
                Assert.That(client.GetDeletionId(), Is.EqualTo(id));
                Assert.That(JsonUtility.FromJson<Journal>(File.ReadAllText(storage)).history.Count, Is.Zero);
                record.history[1].payload = "broken";
                record.history[1].created_unix = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
                File.WriteAllText(storage, JsonUtility.ToJson(record));
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(client.LastError, Does.Contain("read"));
                File.WriteAllText(storage, "{broken");
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(client.GetDeletionId(), Is.Null);
                Assert.That(client.LastError, Does.Contain("read"));
                Assert.That(File.Exists(export), Is.False);
                Assert.That(client.HasConsent, Is.False);
                Assert.That(client.SetConsent(false), Is.True);
                Assert.That(File.Exists(storage), Is.False);
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(game);
                File.Delete(storage);
                File.Delete(export);
            }
        }

        [Test] public void ExportRetryAndFailedSaveOnlyExposeCommittedHistory()
        {
            var config = Configuration();
            string storage = Path.Combine(Application.persistentDataPath, "playtest-lab-" + config.round_id + ".json");
            string export = Path.Combine(Application.temporaryCachePath, config.round_id + ".json");
            var game = new GameObject("Local write errors");
            try
            {
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.ExportLocal(export), Is.False);
                Assert.That(client.BeginRun(), Is.True);
                Assert.That(client.FlushStorage(), Is.True);
                Assert.That(client.ExportLocal(storage), Is.False);
                Assert.That(client.ExportLocal(export), Is.True);
                Assert.That(client.LastError, Is.Null);
                File.Delete(export);
                Directory.CreateDirectory(storage + ".tmp");
                Assert.That(client.Checkpoint("intro"), Is.True);
                Assert.That(client.FlushStorage(), Is.False);
                Assert.That(client.HasConsent, Is.False);
                Directory.Delete(storage + ".tmp");
                Assert.That(client.ExportLocal(export), Is.True);
                Assert.That(File.ReadAllText(export), Does.Contain("run_started").And.Not.Contain("\"type\":\"checkpoint\""));
                Assert.That(client.SetConsent(false), Is.True);
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(game);
                if (Directory.Exists(storage + ".tmp")) Directory.Delete(storage + ".tmp");
                File.Delete(storage);
                File.Delete(export);
            }
        }

        [Test] public void ProtocolFixtureCanBeValidatedByTheServer()
        {
            var config = Configuration();
            var batch = new PendingBatch { batch_id = Guid.NewGuid().ToString("D"), run_id = Guid.NewGuid().ToString("D"), session_id = Guid.NewGuid().ToString("D") };
            batch.events.Add(TelemetryProtocol.Event(1, "run_started", "{}", 0, 0));
            batch.events.Add(TelemetryProtocol.Event(2, "checkpoint", "{\"name\":\"intro\"}", 1000, 0));
            batch.events.Add(TelemetryProtocol.Event(3, "custom_event", TelemetryProtocol.CustomData(config.definition, "jump", new[] { TelemetryProperty.Number("height", 2) }), 1100, 0));
            batch.events.Add(TelemetryProtocol.Event(4, "run_finished", "{\"outcome\":\"completed\"}", 2000, 500));
            string folder = Environment.GetEnvironmentVariable("PLAYTEST_LAB_TEST_OUTPUT");
            if (!string.IsNullOrEmpty(folder))
            {
                Directory.CreateDirectory(folder);
                File.WriteAllText(Path.Combine(folder, "configuration.json"), TelemetryProtocol.ConfigurationJson(config));
                File.WriteAllText(Path.Combine(folder, "batch.json"), TelemetryProtocol.Batch(config, batch, Guid.NewGuid().ToString("D")));
            }
            Assert.That(batch.events.Count, Is.EqualTo(4));
        }

        [Serializable] private sealed class Envelope { public string batch_id; }
        [UnityTest] public IEnumerator RetryAfterRestartPreservesTheExactBatchAndAcknowledgedLocalHistory()
        {
            var reservation = new TcpListener(IPAddress.Loopback, 0);
            reservation.Start();
            int port = ((IPEndPoint)reservation.LocalEndpoint).Port;
            reservation.Stop();
            var config = Configuration();
            config.server_url = "http://127.0.0.1:" + port;
            config.label_sha256 = new string('a', 64);
            var listener = new HttpListener();
            listener.Prefixes.Add(config.server_url + "/");
            listener.Start();
            GameObject game = null;
            string export = Path.Combine(Application.temporaryCachePath, "playtest-" + Guid.NewGuid().ToString("N") + ".json");
            try
            {
                game = new GameObject("Playtest restart test");
                var client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                Assert.That(client.SetConsent(true), Is.True);
                Assert.That(client.BeginRun(), Is.True);
                var incoming = listener.GetContextAsync();
                double deadline = Time.realtimeSinceStartupAsDouble + 10;
                while (!incoming.IsCompleted && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                Assert.That(incoming.IsCompleted, Is.True, client.LastError);
                var first = incoming.Result;
                string original;
                using (var reader = new StreamReader(first.Request.InputStream)) original = reader.ReadToEnd();
                Assert.That(client.Checkpoint("intro"), Is.True);
                Assert.That(client.FinishRun(), Is.True);
                first.Response.StatusCode = 503;
                first.Response.Headers["Retry-After"] = "1";
                first.Response.Close();
                yield return null;
                UnityEngine.Object.DestroyImmediate(game);
                game = new GameObject("Playtest restarted client");
                client = game.AddComponent<PlaytestClient>();
                Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                incoming = listener.GetContextAsync();
                Assert.That(client.SetConsent(true), Is.True);
                deadline = Time.realtimeSinceStartupAsDouble + 10;
                while (!incoming.IsCompleted && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                Assert.That(incoming.IsCompleted, Is.True, client.LastError);
                var retried = incoming.Result;
                string repeated;
                using (var reader = new StreamReader(retried.Request.InputStream)) repeated = reader.ReadToEnd();
                Assert.That(repeated, Is.EqualTo(original), "A lost receipt must never change a batch identifier or payload.");
                Acknowledge(retried, repeated);
                incoming = listener.GetContextAsync();
                deadline = Time.realtimeSinceStartupAsDouble + 10;
                while (!incoming.IsCompleted && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                Assert.That(incoming.IsCompleted, Is.True, client.LastError);
                var remaining = incoming.Result;
                string body;
                using (var reader = new StreamReader(remaining.Request.InputStream)) body = reader.ReadToEnd();
                Acknowledge(remaining, body);
                deadline = Time.realtimeSinceStartupAsDouble + 5;
                while (client.PendingEvents != 0 && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                Assert.That(client.PendingEvents, Is.Zero, client.LastError);
                Assert.That(client.ExportLocal(export), Is.True);
                byte[] exported = File.ReadAllBytes(export);
                Assert.That(exported.Length >= 3 && exported[0] == 0xEF && exported[1] == 0xBB && exported[2] == 0xBF,
                    Is.False, "JSON exports must not begin with a UTF-8 BOM.");
                Assert.That(File.ReadAllText(export), Does.Contain("run_finished"));
                Assert.That(File.ReadAllText(export), Does.Contain("\"label_sha256\":\"" + config.label_sha256 + "\""));
                string evidence = Environment.GetEnvironmentVariable("PLAYTEST_LAB_TEST_OUTPUT");
                if (!string.IsNullOrEmpty(evidence))
                {
                    Directory.CreateDirectory(evidence);
                    File.Copy(export, Path.Combine(evidence, "local-export.json"), true);
                }
                Assert.That(client.SetConsent(false), Is.True);
                Assert.That(client.HasConsent, Is.False);
            }
            finally
            {
                if (game != null) UnityEngine.Object.DestroyImmediate(game);
                listener.Close();
                File.Delete(export);
            }
        }
        [UnityTest] public IEnumerator GoneClearsLocalDataOnlyForTesterErased()
        {
            const string erased = "{\"error\":\"tester_erased\"}";
            foreach (var (response, failCleanup) in new[] {
                ("{\"error\":\"collection_closed\"}", false), ("{\"error\":\"run_expired\"}", false),
                ("{\"error\":\"unknown\"}", false), ("not-json", false), ("", false), (erased, false), (erased, true) })
            {
                var reservation = new TcpListener(IPAddress.Loopback, 0);
                reservation.Start();
                int port = ((IPEndPoint)reservation.LocalEndpoint).Port;
                reservation.Stop();
                var config = Configuration();
                config.server_url = "http://127.0.0.1:" + port;
                var listener = new HttpListener();
                listener.Prefixes.Add(config.server_url + "/");
                listener.Start();
                GameObject game = null;
                string temporary = Path.Combine(Application.persistentDataPath, "playtest-lab-" + config.round_id + ".json.tmp");
                string export = Path.Combine(Application.temporaryCachePath, "playtest-410-" + Guid.NewGuid().ToString("N") + ".json");
                try
                {
                    game = new GameObject("Playtest 410 test");
                    var client = game.AddComponent<PlaytestClient>();
                    Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                    Assert.That(client.SetConsent(true), Is.True);
                    Assert.That(client.BeginRun(), Is.True);
                    string id = client.GetDeletionId();
                    var incoming = listener.GetContextAsync();
                    double deadline = Time.realtimeSinceStartupAsDouble + 10;
                    while (!incoming.IsCompleted && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                    Assert.That(incoming.IsCompleted, Is.True, client.LastError);
                    var ctx = incoming.Result;
                    if (failCleanup) Directory.CreateDirectory(temporary);
                    byte[] payload = Encoding.UTF8.GetBytes(response);
                    ctx.Response.StatusCode = 410;
                    ctx.Response.ContentType = "application/json";
                    ctx.Response.ContentLength64 = payload.Length;
                    ctx.Response.OutputStream.Write(payload, 0, payload.Length);
                    ctx.Response.Close();
                    deadline = Time.realtimeSinceStartupAsDouble + 5;
                    while (client.HasConsent && Time.realtimeSinceStartupAsDouble < deadline) yield return null;
                    Assert.That(client.HasConsent, Is.False);
                    incoming = listener.GetContextAsync();
                    if (response == erased)
                    {
                        if (failCleanup)
                        {
                            Assert.That(client.LastError, Does.Contain("Could not clear"));
                            Directory.Delete(temporary);
                            Assert.That(client.SetConsent(false), Is.True);
                        }
                        Assert.That(client.GetDeletionId(), Is.Null);
                        Assert.That(client.ExportLocal(export), Is.False);
                    }
                    else
                    {
                        Assert.That(client.GetDeletionId(), Is.EqualTo(id));
                        Assert.That(client.ExportLocal(export), Is.True);
                        File.Delete(export);
                        Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(Configuration())), Is.True);
                        Assert.That(client.ExportLocal(export), Is.False, "Never relabel another round's events.");
                        Assert.That(client.GetDeletionId(), Is.Null);
                        UnityEngine.Object.DestroyImmediate(game);
                        game = new GameObject("Reopened after HTTP 410");
                        client = game.AddComponent<PlaytestClient>();
                        Assert.That(client.Configure(TelemetryProtocol.ConfigurationJson(config)), Is.True);
                        Assert.That(client.ExportLocal(export), Is.True, client.LastError);
                        Assert.That(File.ReadAllText(export), Does.Contain(id).And.Contain(config.round_id));
                        Assert.That(client.GetDeletionId(), Is.EqualTo(id));
                        Assert.That(client.HasConsent, Is.False);
                        Assert.That(client.PendingEvents, Is.Zero);
                        yield return new WaitForSecondsRealtime(1.1f);
                        Assert.That(incoming.IsCompleted, Is.False, "Local actions must not resume uploads.");
                        Assert.That(client.SetConsent(false), Is.True);
                        Assert.That(File.Exists(export), Is.True);
                    }
                }
                finally
                {
                    if (game != null) UnityEngine.Object.DestroyImmediate(game);
                    listener.Close();
                    if (Directory.Exists(temporary)) Directory.Delete(temporary);
                    File.Delete(export);
                }
            }
        }
        private static void Acknowledge(HttpListenerContext context, string body)
        {
            // Accepted count may be zero on an idempotent receipt; identity is what clears the queue.
            string id = JsonUtility.FromJson<Envelope>(body).batch_id;
            byte[] receipt = Encoding.UTF8.GetBytes("{\"receipt_id\":\"" + Guid.NewGuid().ToString("D") + "\",\"batch_id\":\"" + id + "\",\"accepted_events\":0}");
            context.Response.StatusCode = 201;
            context.Response.ContentType = "application/json";
            context.Response.ContentLength64 = receipt.Length;
            context.Response.OutputStream.Write(receipt, 0, receipt.Length);
            context.Response.Close();
        }
    }
}
