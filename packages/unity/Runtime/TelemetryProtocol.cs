using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;
using UnityEngine;

namespace PlaytestLab
{
    [Serializable] public sealed class TelemetryDefinition
    {
        public int version;
        public string[] checkpoints;
        public EventDefinition[] events;
    }
    [Serializable] public sealed class EventDefinition { public string name; public PropertyDefinition[] fields; }
    [Serializable] public sealed class PropertyDefinition
    {
        public string name, type;
        public double min, max;
        public string[] choices;
    }
    [Serializable] public sealed class TelemetryConfiguration
    {
        public int format_version;
        public string server_url, adapter, build_id, round_id, collection_id, closes_at, label_sha256, label_status;
        public bool is_test;
        public TelemetryDefinition definition;
    }

    /// <summary>A declared property value. Strings must be predefined options, never arbitrary text.</summary>
    public readonly struct TelemetryProperty
    {
        public readonly string Name;
        internal readonly string Kind, Text;
        internal readonly double Numeric;
        internal readonly bool Flag;
        private TelemetryProperty(string name, string kind, double numeric = 0, bool flag = false, string text = null)
        { Name = name; Kind = kind; Numeric = numeric; Flag = flag; Text = text; }
        public static TelemetryProperty Number(string name, double value) => new TelemetryProperty(name, "number", value);
        public static TelemetryProperty Integer(string name, int value) => new TelemetryProperty(name, "integer", value);
        public static TelemetryProperty Boolean(string name, bool value) => new TelemetryProperty(name, "boolean", flag: value);
        public static TelemetryProperty Option(string name, string value) => new TelemetryProperty(name, "enum", text: value);
    }

    internal static class TelemetryProtocol
    {
        private static readonly Regex Identifier = new Regex(@"\A[a-z][a-z0-9_]{0,47}\z");
        private static readonly Regex ClosingZone = new Regex(@"(Z|[+-]\d{2}:\d{2})\z");
        private static readonly Regex LabelSha = new Regex(@"\A[0-9a-f]{64}\z");
        [Serializable] private sealed class JsonString { public string value; }
        [Serializable] private sealed class ErrorBody { public string error; }
        [Serializable] private sealed class Clock
        { public long elapsed_ms, simulation_ms, planning_ms, background_ms, excluded_ms; }
        [Serializable] private sealed class Header
        { public string event_id; public int sequence; public string type, phase = "playtest"; public Clock clock; }
        internal static string Quote(string value)
        {
            string encoded = JsonUtility.ToJson(new JsonString { value = value });
            return encoded.Substring(9, encoded.Length - 10);
        }
        internal static bool IsId(string value) => value != null && value.Length == 36 && value[14] == '4'
            && value == value.ToLowerInvariant() && Guid.TryParseExact(value, "D", out _);
        private static bool IsName(string value) => value != null && Identifier.IsMatch(value);
        internal static DateTimeOffset Closing(TelemetryConfiguration config)
        {
            if (config.closes_at == null || !ClosingZone.IsMatch(config.closes_at))
                throw new ArgumentException("Closing time needs an explicit time zone.");
            return DateTimeOffset.Parse(config.closes_at, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind);
        }
        internal static string ServerOrigin(string value)
        {
            if (!Uri.TryCreate(value, UriKind.Absolute, out var uri)
                || uri.UserInfo != "" || uri.Query != "" || uri.Fragment != "" || uri.AbsolutePath != "/"
                || !value.StartsWith(uri.Scheme + "://", StringComparison.OrdinalIgnoreCase)
                || value.TrimEnd('/').IndexOf('/', uri.Scheme.Length + 3) >= 0
                || value.IndexOfAny(new[] { '\\', '?', '#', '@' }) >= 0
                || !(uri.Scheme == "https" || (uri.Scheme == "http"
                    && (uri.Host == "localhost" || uri.Host == "127.0.0.1" || uri.Host == "[::1]"))))
                throw new ArgumentException("Use HTTPS, or HTTP on localhost for development.");
            return uri.GetLeftPart(UriPartial.Authority);
        }

        internal static TelemetryConfiguration ParseConfiguration(string json)
        {
            if (json == null || Encoding.UTF8.GetByteCount(json) > 65536) throw new ArgumentException("Configuration too large.");
            var config = JsonUtility.FromJson<TelemetryConfiguration>(json);
            if (config == null || config.format_version != 1 || config.adapter != "standard-1"
                || !IsId(config.build_id) || !IsId(config.round_id) || !IsId(config.collection_id))
                throw new ArgumentException("Invalid Playtest Lab configuration.");
            if (!string.IsNullOrEmpty(config.label_sha256) && !LabelSha.IsMatch(config.label_sha256))
                throw new ArgumentException("Label hash must be 64 lowercase hexadecimal characters.");
            if (!string.IsNullOrEmpty(config.label_status) && config.label_status != "draft" && config.label_status != "final")
                throw new ArgumentException("Invalid data label status.");
            ServerOrigin(config.server_url); // Preserve the exact public URL for label verification.
            Closing(config);
            var definition = config.definition;
            if (definition == null || definition.version != 1 || definition.checkpoints == null || definition.events == null
                || definition.checkpoints.Length > 32 || definition.events.Length > 24)
                throw new ArgumentException("Invalid telemetry definition.");
            var names = new HashSet<string>();
            foreach (string checkpoint in definition.checkpoints)
                if (!IsName(checkpoint) || !names.Add(checkpoint)) throw new ArgumentException("Invalid checkpoint definition.");
            names.Clear();
            int propertyCount = 0;
            foreach (var item in definition.events)
            {
                if (item == null || !IsName(item.name) || !names.Add(item.name) || item.fields == null || item.fields.Length > 8)
                    throw new ArgumentException("Invalid event definition.");
                var fields = new HashSet<string>();
                propertyCount += item.fields.Length;
                if (propertyCount > 96) throw new ArgumentException("Too many properties in this build.");
                foreach (var field in item.fields)
                {
                    if (field == null || !IsName(field.name) || !fields.Add(field.name)) throw new ArgumentException("Invalid property definition.");
                    if (field.type == "number" || field.type == "integer")
                    {
                        if (double.IsNaN(field.min) || double.IsNaN(field.max) || field.min < -1e9 || field.max > 1e9 || field.min > field.max)
                            throw new ArgumentException("Invalid numeric bounds.");
                    }
                    else if (field.type == "enum")
                    {
                        if (field.choices == null || field.choices.Length == 0 || field.choices.Length > 16)
                            throw new ArgumentException("Invalid predefined options.");
                        var options = new HashSet<string>();
                        foreach (string choice in field.choices)
                            if (!IsName(choice) || !options.Add(choice)) throw new ArgumentException("Invalid predefined option.");
                    }
                    else if (field.type != "boolean") throw new ArgumentException("Unsupported property type.");
                }
            }
            return config;
        }
        internal static string ParseErrorCode(string json)
        {
            if (string.IsNullOrEmpty(json) || Encoding.UTF8.GetByteCount(json) > 16384) return null;
            try
            {
                var parsed = JsonUtility.FromJson<ErrorBody>(json);
                return string.IsNullOrEmpty(parsed?.error) ? null : parsed.error;
            }
            catch (ArgumentException) { return null; }
        }
        internal static string DescribeUploadError(long status, string errorCode, bool retryable)
        {
            switch (errorCode)
            {
                case "collection_paused":
                    return "Collection is paused (collection_paused). Local records retained for retry.";
                case "origin_denied":
                    return "Web origin rejected (origin_denied). Match the round's HTTPS origin in the server allowlist.";
                case "schema_invalid":
                    return "Batch rejected (schema_invalid). Validate the configuration and local export with the CLI.";
                case "rate_limited":
                case "quota_exceeded":
                    return "Upload rate limited (" + errorCode + "). Local records retained for retry.";
                case "collection_disabled":
                    return "Server collection is disabled (collection_disabled). Ask the operator to check server settings.";
                case "collection_unavailable":
                    return "Collection not found (collection_unavailable). Check the round configuration.";
                case "content_conflict":
                    return "Batch content conflict (content_conflict). Export your record for inspection.";
                case "session_conflict":
                    return "Session conflict (session_conflict). Export your record for inspection.";
                case "clock_reversal":
                    return "Session clock reversal (clock_reversal). Export your record for inspection.";
                case "payload_too_large":
                    return "Batch exceeds the upload limit (payload_too_large).";
                case "unsupported_media_type":
                    return "Unsupported upload format (unsupported_media_type).";
                case "unsupported_version":
                    return "Unsupported SDK protocol version (unsupported_version). Update the Playtest Lab SDK.";
                case "storage_unavailable":
                    return "Server storage unavailable (storage_unavailable). Local records retained for retry.";
                case "invalid_json":
                    return "Malformed upload JSON (invalid_json).";
                case "method_not_allowed":
                    return "Upload method rejected (method_not_allowed). Check server URL and SDK version.";
                default:
                    if (retryable)
                        return status == 0
                            ? "Server unreachable. Local records retained for retry."
                            : "Upload deferred (HTTP " + status + "). Local records retained for retry.";
                    return "Upload rejected (HTTP " + status + "). Validate the configuration and local export before retrying.";
            }
        }
        internal static string CustomData(TelemetryDefinition definition, string name, TelemetryProperty[] properties)
        {
            var item = Array.Find(definition.events, value => value.name == name);
            string eventLabel = name ?? "";
            if (item == null) throw new ArgumentException("Event '" + eventLabel + "' is not declared in this build.");
            if (properties == null || item.fields.Length != properties.Length)
                throw new ArgumentException("Event '" + eventLabel + "' expects " + item.fields.Length + " declared properties.");
            var names = new HashSet<string>();
            var pairs = new List<string>();
            foreach (var property in properties)
            {
                string propertyLabel = property.Name ?? "";
                var field = Array.Find(item.fields, value => value.name == property.Name);
                if (field == null || !names.Add(property.Name))
                    throw new ArgumentException("Property '" + propertyLabel + "' on event '" + eventLabel + "' is undeclared or duplicate.");
                string value;
                if (field.type == "boolean" && property.Kind == "boolean") value = property.Flag ? "true" : "false";
                else if (field.type == "enum" && property.Kind == "enum" && Array.IndexOf(field.choices, property.Text) >= 0) value = Quote(property.Text);
                else if ((field.type == "number" || field.type == "integer") && (property.Kind == "number" || property.Kind == "integer")
                    && !double.IsNaN(property.Numeric) && !double.IsInfinity(property.Numeric) && property.Numeric >= field.min && property.Numeric <= field.max
                    && (field.type != "integer" || Math.Truncate(property.Numeric) == property.Numeric))
                    value = property.Numeric.ToString("R", CultureInfo.InvariantCulture);
                else throw new ArgumentException("Property '" + propertyLabel + "' on event '" + eventLabel + "' does not match its declared type or bounds.");
                pairs.Add(Quote(property.Name) + ":" + value);
            }
            return "{\"name\":" + Quote(name) + ",\"properties\":{" + string.Join(",", pairs) + "}}";
        }
        internal static string ConfigurationJson(TelemetryConfiguration config)
        {
            var checkpoints = new List<string>();
            foreach (string name in config.definition.checkpoints) checkpoints.Add(Quote(name));
            var events = new List<string>();
            foreach (var item in config.definition.events)
            {
                var fields = new List<string>();
                foreach (var field in item.fields)
                {
                    string json = "{\"name\":" + Quote(field.name) + ",\"type\":" + Quote(field.type);
                    if (field.type == "number" || field.type == "integer")
                        json += ",\"min\":" + field.min.ToString("R", CultureInfo.InvariantCulture) + ",\"max\":" + field.max.ToString("R", CultureInfo.InvariantCulture);
                    else if (field.type == "enum")
                    {
                        var choices = new List<string>();
                        foreach (string choice in field.choices) choices.Add(Quote(choice));
                        json += ",\"choices\":[" + string.Join(",", choices) + "]";
                    }
                    fields.Add(json + "}");
                }
                events.Add("{\"name\":" + Quote(item.name) + ",\"fields\":[" + string.Join(",", fields) + "]}");
            }
            return "{\"format_version\":1,\"server_url\":" + Quote(config.server_url) + ",\"adapter\":\"standard-1\",\"build_id\":" + Quote(config.build_id)
                + ",\"round_id\":" + Quote(config.round_id) + ",\"collection_id\":" + Quote(config.collection_id) + ",\"closes_at\":" + Quote(config.closes_at)
                + (string.IsNullOrEmpty(config.label_sha256) ? "" : ",\"label_sha256\":" + Quote(config.label_sha256))
                + (string.IsNullOrEmpty(config.label_status) ? "" : ",\"label_status\":" + Quote(config.label_status))
                + ",\"is_test\":" + (config.is_test ? "true" : "false") + ",\"definition\":{\"version\":1,\"checkpoints\":[" + string.Join(",", checkpoints)
                + "],\"events\":[" + string.Join(",", events) + "]}}";
        }
        internal static string Event(int sequence, string kind, string data, long simulation, long background, long excluded = 0)
        {
            var header = new Header { event_id = Guid.NewGuid().ToString("D"), sequence = sequence, type = kind,
                clock = new Clock { elapsed_ms = simulation + background + excluded, simulation_ms = simulation, background_ms = background, excluded_ms = excluded } };
            string json = JsonUtility.ToJson(header);
            return json.Substring(0, json.Length - 1) + ",\"data\":" + data + "}";
        }
        internal static bool IsStoredEvent(string payload)
        {
            if (string.IsNullOrEmpty(payload) || Encoding.UTF8.GetByteCount(payload) > 2048) return false;
            var header = JsonUtility.FromJson<Header>(payload);
            return header != null && IsId(header.event_id) && header.sequence > 0 && IsName(header.type) && header.clock != null;
        }
        internal static string Batch(TelemetryConfiguration config, PendingBatch batch, string tester)
        {
            return "{\"schema_version\":\"1.0\",\"adapter\":\"standard-1\",\"collection_id\":" + Quote(config.collection_id)
                + ",\"build_id\":" + Quote(config.build_id) + ",\"round_id\":" + Quote(config.round_id)
                + ",\"tester_id\":" + Quote(tester) + ",\"run_id\":" + Quote(batch.run_id) + ",\"session_id\":" + Quote(batch.session_id)
                + ",\"batch_id\":" + Quote(batch.batch_id) + ",\"participation_version\":\"playtests-v1\",\"coverage\":\"from_start\",\"events\":["
                + string.Join(",", batch.events) + "]}";
        }
    }
    [Serializable] internal sealed class PendingBatch
    {
        public string batch_id, run_id, session_id;
        public long created_unix;
        public bool sealed_batch;
        public List<string> events = new List<string>();
    }
    [Serializable] internal sealed class LocalEvent
    { public string run_id, session_id, payload; public long created_unix; }
    [Serializable] internal sealed class Journal
    {
        public int format_version = 1;
        public string build_id, collection_id;
        public string tester_id;
        public List<PendingBatch> pending = new List<PendingBatch>();
        public List<LocalEvent> history = new List<LocalEvent>();
        public int history_omitted;
    }
}
